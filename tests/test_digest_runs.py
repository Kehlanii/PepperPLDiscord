from __future__ import annotations

import asyncio
import datetime
import json
import logging
from typing import Any

import aiohttp
import discord
import pytest
from support.clock import WARSAW, local, real_connect
from support.pepper import Deal
from support.sim import Sim, require
from support.steps import add_schedule

from utils.digests import _group_reason

SLUG = "podzespoly-komputerowe"
OTHER = "lampy"
MONITORS = "monitory"
CHANNEL = 1001
MONITOR_CHANNEL = 1002
DAY = "2027-01-12"
NEXT_DAY = "2027-01-13"
NINE = f"{DAY} 09:00"
MINUTE = datetime.timedelta(minutes=1)


def boot(sim: Sim, when: str = f"{DAY} 08:00") -> None:
    sim.env["FLIGHT_CHANNEL_ID"] = "1002"
    sim.boot(when)


def deal(number: int = 1, *, published: str = f"{DAY} 07:00", slug: str = SLUG) -> Deal:
    return Deal(1400000 + number, f"Okazja {number}", published=published, groups=(slug,))


def start(sim: Sim, when: str = f"{DAY} 08:00", schedule: str = "daily 09:00") -> Deal:
    boot(sim, when)
    booted = local(when)
    target = deal(published=(booted - datetime.timedelta(hours=1)).strftime("%Y-%m-%d %H:%M"))
    sim.site.add(target)
    add_schedule(sim, f"{SLUG} {schedule} <#{CHANNEL}>")
    return target


def offline_sql(sim: Sim, *statements: str) -> None:
    require(not sim.alive, "the bot still uses the database")
    conn = real_connect(str(sim.db_path))
    try:
        for statement in statements:
            conn.execute(statement)
        conn.commit()
    finally:
        conn.close()


def group_requests(sim: Sim, slug: str = SLUG, since: str = NINE) -> list[datetime.datetime]:
    return [
        request.at
        for request in sim.site.requests
        if request.path_qs == f"/rss/grupa/{slug}" and request.at >= local(since)
    ]


def digest_times(sim: Sim) -> list[str]:
    return [
        message.at.astimezone(WARSAW).strftime("%Y-%m-%d %H:%M")
        for message in sim.discord.sent(channel=CHANNEL)
    ]


def next_run(sim: Sim) -> str:
    [(stamp,)] = sim.sql("SELECT next_run FROM digest_runs WHERE digest = 'category:1'")
    return datetime.datetime.fromtimestamp(stamp, tz=WARSAW).strftime("%Y-%m-%d %H:%M")


def warnings(sim: Sim, part: str) -> list[str]:
    records = sim.logged(logging.WARNING)
    return [record.getMessage() for record in records if part in record.getMessage()]


def slow_group_feed(
    sim: Sim, slug: str, seconds: float = 20
) -> list[datetime.datetime]:
    asked: list[datetime.datetime] = []
    original = sim.site.handle

    async def handle(session: Any, method: str, url: Any, timeout: Any) -> Any:
        if url.path == f"/rss/grupa/{slug}":
            asked.append(sim.now)
            await asyncio.sleep(seconds)
        return await original(session, method, url, timeout)

    sim.monkeypatch.setattr(sim.site, "handle", handle)
    return asked


def run_until_asked(sim: Sim, asked: list[datetime.datetime]) -> None:
    for _ in range(180):
        if asked:
            return
        sim.run_for(seconds=1)
    require(False, "the group feed was never asked")


@pytest.mark.parametrize(
    ("schedule", "last_run", "boot_at", "expected"),
    [
        pytest.param(
            "daily 09:00",
            "2027-01-12 07:58:30",
            "2027-01-12 08:59",
            "2027-01-13 09:00",
            id="sent_early_today",
        ),
        pytest.param(
            "daily 09:00",
            "2027-01-11 07:58:30",
            "2027-01-12 08:30",
            "2027-01-12 09:00",
            id="sent_yesterday",
        ),
        # Monday 00:28:30 in Poland is still Sunday in UTC
        pytest.param(
            "biweekly 00:30 monday",
            "2027-01-10 23:28:30",
            "2027-01-18 00:10",
            "2027-01-25 00:30",
            id="biweekly_off_week",
        ),
    ],
)
def test_first_digest_after_the_upgrade(
    sim: Sim, schedule: str, last_run: str, boot_at: str, expected: str
) -> None:
    before = (local(boot_at) - datetime.timedelta(minutes=9)).strftime("%Y-%m-%d %H:%M")
    start(sim, before, schedule)
    sim.kill()
    offline_sql(
        sim,
        "DROP TABLE notices",
        "DROP TABLE digest_runs",
        "DROP TABLE group_deals",
        "DROP TABLE group_feeds",
        "ALTER TABLE category_configs DROP COLUMN words",
        "PRAGMA user_version = 3",
        f"UPDATE category_configs SET last_run = '{last_run}'",  # noqa: S608
    )
    sim.boot(boot_at)
    require(sim.sql("PRAGMA user_version") == [(7,)], "the database was not upgraded")
    sim.run_for(hours=3)
    due = local(expected)
    if due > sim.now:
        assert digest_times(sim) == [], f"digests left at {digest_times(sim)} on the first day"
        sim.skip_to(due - 10 * MINUTE)
        sim.run_until(due + 10 * MINUTE)
    messages = sim.discord.sent(channel=CHANNEL)
    assert len(messages) == 1, f"digests left at {digest_times(sim)}, expected one at {expected}"
    assert due <= messages[0].at <= due + 2 * MINUTE, f"the digest left at {messages[0].at}"


def test_refused_digest_asks_the_group_feed_once_and_sends_now_and_then(sim: Sim) -> None:
    target = start(sim)
    sim.discord.fail("send", 403, 50013, "Missing Permissions", channel=CHANNEL)
    sim.run_until(f"{DAY} 12:00")
    assert len(group_requests(sim)) == 1, f"the group feed was asked at {group_requests(sim)}"
    tries = [refusal["at"] for refusal in sim.discord.refused]
    assert len(tries) >= 10, f"only {len(tries)} sends in three hours"
    gaps = [later - earlier for earlier, later in zip(tries, tries[1:], strict=False)]
    assert min(gaps) >= 14 * MINUTE, f"gaps between the sends were {gaps}"
    logged = warnings(sim, "category:1")
    assert len(logged) == 1, f"one outage was logged as {logged}"
    sim.discord.heal()
    sim.run_until(f"{DAY} 12:20")
    got = sim.discord.delivered(target, channel=CHANNEL)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times, expected 1"


def test_group_without_a_feed_keeps_the_run_open(sim: Sim) -> None:
    target = start(sim)
    sim.site.remove(target)
    sim.run_until(f"{DAY} 12:10")
    assert len(group_requests(sim)) == 4, f"the group feed was asked at {group_requests(sim)}"
    assert next_run(sim) == NINE, f"the next run is {next_run(sim)}"
    logged = warnings(sim, SLUG)
    assert len(logged) == 1, f"warnings were {logged}"


@pytest.mark.parametrize("command", ["rm", "pause"])
def test_digest_stopped_while_its_group_feed_is_read(sim: Sim, command: str) -> None:
    target = start(sim)
    lamp = deal(2, slug=OTHER)
    sim.site.add(lamp)
    add_schedule(sim, f"{OTHER} daily 09:00 <#{CHANNEL}>")
    async def read_groups(bot: Any) -> None:
        for slug in (SLUG, OTHER):
            await bot.source.group(slug, for_digest=True)

    sim.call(read_groups)
    asked = slow_group_feed(sim, SLUG)
    sim.run_until(f"{DAY} 08:59")
    run_until_asked(sim, asked)
    require(not group_requests(sim, OTHER), "the other digest was first")
    sim.say(2, f"p cat {command}:{SLUG}", admin=True)
    sim.run_until(f"{DAY} 10:00")
    errors = [record.getMessage() for record in sim.logged(logging.ERROR)]
    assert not errors, f"errors were {errors}"
    assert not sim.discord.delivered(target, channel=CHANNEL), "the stopped digest was sent"
    left = sim.sql("SELECT thread_id, state FROM deliveries WHERE recipient = 'category:1'")
    assert not left, f"the stopped digest left deliveries {left}"
    assert len(asked) == 1, f"the group feed of the stopped digest was asked at {asked}"
    got = sim.discord.delivered(lamp, channel=CHANNEL)
    assert len(got) == 1, f"the other digest came {len(got)} times"
    assert got[0].at <= asked[0] + MINUTE, f"the other digest left at {got[0].at}"
    if command == "pause":
        assert next_run(sim) == NINE, f"pausing moved the run to {next_run(sim)}"
    else:
        assert not sim.sql("SELECT 1 FROM digest_runs WHERE digest = 'category:1'")


def test_digest_paused_between_offer_and_send(sim: Sim) -> None:
    start(sim)
    outbox = sim.bot.outbox
    database = sim.bot.db
    original = outbox.offer
    offered: list[int] = []

    async def offer(recipient: Any, deals: Any, **more: Any) -> None:
        await original(recipient, deals, **more)
        offered.append(len(deals))
        await database.update_category_status(800, SLUG, "paused")

    sim.monkeypatch.setattr(outbox, "offer", offer)
    sim.run_until(f"{DAY} 10:00")
    require(offered == [1], f"offers were {offered}")
    assert digest_times(sim) == [], f"a paused digest was sent at {digest_times(sim)}"
    assert next_run(sim) == NINE, f"the run moved to {next_run(sim)}"


@pytest.mark.parametrize("accepted", [True, False])
def test_crash_during_the_send_leaves_one_digest(sim: Sim, accepted: bool) -> None:
    target = start(sim)
    sim.discord.crash_on_send(accepted=accepted)
    sim.run_until(f"{DAY} 09:10")
    require(not sim.alive, "the planned crash did not happen")
    late = deal(2, published=f"{DAY} 09:30")
    sim.site.add(late)
    sim.boot(f"{DAY} 10:05")
    sim.run_until(f"{DAY} 11:00")
    assert len(digest_times(sim)) == 1, f"digests for one run left at {digest_times(sim)}"
    got = sim.discord.delivered(target, channel=CHANNEL)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times, expected 1"
    assert len(group_requests(sim)) == 1, f"the group feed was asked at {group_requests(sim)}"
    assert next_run(sim) == f"{NEXT_DAY} 09:00", f"the next run is {next_run(sim)}"
    sim.skip_to(f"{NEXT_DAY} 08:50")
    sim.run_until(f"{NEXT_DAY} 09:10")
    got = sim.discord.delivered(late, channel=CHANNEL)
    assert len(got) == 1, f"deal {late.id} delivered {len(got)} times the next day"


def test_restarts_do_not_ask_a_broken_group_feed_again(sim: Sim) -> None:
    target = start(sim)
    sim.site.fail(503, "/rss/grupa")
    sim.run_until(f"{DAY} 09:05")
    require(len(group_requests(sim)) == 1, "the group feed was not asked at nine")
    for _ in range(10):
        sim.boot(sim.now + datetime.timedelta(seconds=45))
        sim.run_for(seconds=5)
    assert len(group_requests(sim)) == 1, f"the group feed was asked at {group_requests(sim)}"
    sim.site.heal()
    sim.run_until(f"{DAY} 09:20")
    got = sim.discord.delivered(target, channel=CHANNEL)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times, expected 1"


def test_death_while_the_group_feed_is_read_is_tried_at_the_next_boot(sim: Sim) -> None:
    target = start(sim)
    asked = slow_group_feed(sim, SLUG, seconds=10)
    sim.run_until(f"{DAY} 08:59")
    run_until_asked(sim, asked)
    sim.boot(sim.now + MINUTE)
    sim.run_for(seconds=30)
    got = sim.discord.delivered(target, channel=CHANNEL)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times, expected 1"


@pytest.mark.parametrize("text", ["{", "[]", "null", '{"planned": "x"}'])
def test_unreadable_progress_counts_as_none(sim: Sim, text: str) -> None:
    start(sim)
    sim.kill()
    offline_sql(sim, f"UPDATE digest_runs SET progress = '{text}'")  # noqa: S608
    sim.boot(f"{DAY} 09:30")
    sim.run_until(f"{DAY} 10:00")
    assert len(digest_times(sim)) == 1, f"digests left at {digest_times(sim)}"
    logged = warnings(sim, "unreadable progress")
    assert len(logged) == 1, f"warnings were {logged}"


@pytest.mark.parametrize(
    ("note", "expected"),
    [
        pytest.param(
            "⚠️ Group feeds blocked since 2027-01-12 09:00: "
            "new deals come from the main feed, by words.",
            "group feed blocked: group feeds blocked since 2027-01-12 09:00",
            id="blocked",
        ),
        pytest.param(
            "⚠️ Group feeds unreadable since 2027-01-12 09:00: "
            "new deals come from the main feed, by words.",
            "group feed unreadable: group feeds unreadable since 2027-01-12 09:00",
            id="unreadable",
        ),
        pytest.param(
            "⚠️ Group feeds down since 2027-01-12 09:00: "
            "their deals follow when they answer.",
            "group feed down: group feeds down since 2027-01-12 09:00",
            id="down",
        ),
        pytest.param(
            "⚠️ Pepper.pl has no feed for this group: "
            "new deals come from the main feed, by words.",
            "group feed unknown: pepper.pl has no feed for this group",
            id="unknown",
        ),
    ],
)
def test_group_reason_reads_the_state_from_the_note(note: str, expected: str) -> None:
    assert _group_reason(note) == expected


@pytest.mark.parametrize("restarts", [False, True], ids=["running", "restarts"])
@pytest.mark.parametrize("fault", ["send", "group_feed"])
def test_each_replaced_run_is_logged_once(sim: Sim, fault: str, restarts: bool) -> None:
    start(sim)
    if fault == "send":
        sim.discord.fail("send", 403, 50013, "Missing Permissions", channel=CHANNEL)
        reason = "1 deals waiting: HTTP 403 (50013): Missing Permissions"
    else:
        sim.site.fail(503, "/rss/grupa")
        sim.run_until(f"{DAY} 08:05")
        failed = next(
            request.at for request in sim.site.requests if request.status == 503
        )
        since = failed.astimezone(WARSAW).strftime("%Y-%m-%d %H:%M")
        reason = f"group feed down: group feeds down since {since}"
    for day in range(12, 16):
        if restarts and day > 12:
            sim.skip_to(f"2027-01-{day} 08:50")
        sim.run_until(f"2027-01-{day} 09:10")
    if restarts:
        sim.boot(sim.now + MINUTE)
        sim.run_for(minutes=20)
    logged = [text for text in warnings(sim, "was not done") if not text.startswith("flights")]
    assert len(logged) == 3, f"warnings were {logged}"
    for day, text in zip((12, 13, 14), logged, strict=True):
        start_of_text = f"category:1 ({SLUG}): run of 2027-01-{day} 09:00 was not done: {reason}"
        assert text.startswith(start_of_text), f"the warning for day {day} was {text!r}"
    assert not warnings(sim, "missed"), f"tried runs were called missed: {warnings(sim, 'missed')}"


@pytest.mark.parametrize("failed_first", [False, True], ids=["off", "failed_then_off"])
def test_runs_missed_while_the_bot_was_off_are_logged_once(sim: Sim, failed_first: bool) -> None:
    start(sim)
    if failed_first:
        sim.site.fail(503, "/rss/grupa")
        sim.run_until(f"{DAY} 09:10")
    sim.kill()
    sim.site.fail(503, "/rss/grupa")
    sim.boot("2027-01-15 12:00")
    sim.run_for(minutes=2)
    sim.boot(sim.now + MINUTE)
    sim.run_for(minutes=30)
    count, first = (2, "2027-01-13") if failed_first else (3, DAY)
    expected = (
        f"category:1 ({SLUG}): missed {count} run(s) from {first} 09:00 to 2027-01-14 09:00, "
        "one late digest instead"
    )
    missed = [text for text in warnings(sim, "missed") if not text.startswith("flights")]
    assert missed == [expected]
    assert len(warnings(sim, "was not done")) == int(failed_first)
    sim.site.heal()
    sim.run_for(minutes=20)
    assert len(digest_times(sim)) == 1, f"digests left at {digest_times(sim)}"


def test_missed_runs_are_logged_once_when_the_late_try_dies(sim: Sim) -> None:
    start(sim)
    sim.kill()
    asked = slow_group_feed(sim, SLUG, seconds=10)
    sim.boot("2027-01-15 12:00")
    run_until_asked(sim, asked)
    sim.boot(sim.now + MINUTE)
    sim.run_for(minutes=2)
    assert len(warnings(sim, "missed 3 run(s)")) == 1, f"warnings were {warnings(sim, 'missed')}"
    assert len(digest_times(sim)) == 1, f"digests left at {digest_times(sim)}"


def test_long_rate_limit_neither_loses_nor_doubles_a_deal(sim: Sim) -> None:
    target = start(sim)
    http = sim.bot.http
    assert http.max_ratelimit_timeout == 60.0
    original = http.send_message
    raised: list[datetime.datetime] = []

    def send_message(channel_id: int, *, params: Any) -> Any:
        if channel_id == CHANNEL and not raised:
            raised.append(sim.now)
            raise discord.RateLimited(1800)
        return original(channel_id, params=params)

    sim.monkeypatch.setattr(http, "send_message", send_message)
    sim.run_until(f"{DAY} 09:05")
    require(len(raised) == 1, "the rate limit was never hit")
    states = sim.sql("SELECT state FROM deliveries WHERE recipient = 'category:1'")
    assert states == [("sending",)], f"after the rate limit the rows were {states}"
    assert digest_times(sim) == [], f"digests left at {digest_times(sim)}"
    sim.run_until(f"{DAY} 12:00")
    got = sim.discord.delivered(target, channel=CHANNEL)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times, expected 1"
    assert next_run(sim) == f"{NEXT_DAY} 09:00", f"the next run is {next_run(sim)}"


@pytest.mark.parametrize("damage", ["nested", "far_group_after"])
def test_damaged_progress_delays_no_digest(sim: Sim, damage: str) -> None:
    target = start(sim)
    lamp = deal(2, slug=OTHER)
    sim.site.add(lamp)
    add_schedule(sim, f"{OTHER} daily 09:00 <#{CHANNEL}>")
    sim.kill()
    nine = local(NINE)
    text = "[" * 100_000
    if damage == "far_group_after":
        text = json.dumps(
            {
                "planned": nine.timestamp(),
                "group_done": False,
                "group_after": (nine + datetime.timedelta(days=300)).timestamp(),
                "feed_done": False,
                "note": None,
                "sent": 0,
                "reason": None,
            }
        )
    offline_sql(
        sim,
        f"UPDATE digest_runs SET progress = '{text}' WHERE digest = 'category:1'",  # noqa: S608
    )
    sim.boot(f"{DAY} 08:50")
    sim.run_until(f"{DAY} 09:02")
    for item in (lamp, target):
        got = sim.discord.delivered(item, channel=CHANNEL)
        assert len(got) == 1, f"deal {item.id} delivered {len(got)} times by 09:02, expected 1"
    errors = [record.getMessage() for record in sim.logged(logging.ERROR)]
    assert not errors, f"errors were {errors}"


def test_digest_with_a_failing_state_costs_only_itself(sim: Sim) -> None:
    target = start(sim)
    lamp = deal(2, slug=OTHER)
    sim.site.add(lamp)
    add_schedule(sim, f"{OTHER} daily 09:00 <#{CHANNEL}>")
    digests = sim.bot.digests
    original = digests._current_try
    broken = True

    async def current_try(run: Any, *args: Any) -> Any:
        if broken and run.name == "category:1":
            raise RuntimeError("no state")
        return await original(run, *args)

    def errors() -> int:
        return len([r for r in sim.logged(logging.ERROR) if "category:1" in r.getMessage()])

    sim.monkeypatch.setattr(digests, "_current_try", current_try)
    sim.run_until(f"{DAY} 09:10")
    got = sim.discord.delivered(lamp, channel=CHANNEL)
    assert len(got) == 1, f"the other digest came {len(got)} times"
    assert got[0].at <= local(NINE) + 2 * MINUTE, f"the other digest left at {got[0].at}"
    assert not sim.discord.delivered(target, channel=CHANNEL), "the broken digest was sent"
    assert errors() == 1, f"ten minutes of one fault were logged {errors()} times"
    broken = False
    sim.run_until(f"{DAY} 09:12")
    got = sim.discord.delivered(target, channel=CHANNEL)
    assert len(got) == 1, f"the repaired digest came {len(got)} times"
    broken = True
    sim.run_until(f"{NEXT_DAY} 09:10")
    assert errors() == 2, f"two faults were logged {errors()} times"


@pytest.mark.parametrize(
    "failure",
    [
        pytest.param(None, id="refused"),
        pytest.param(discord.RateLimited(1800), id="rate_limit"),
        pytest.param(aiohttp.ClientConnectionError("no route"), id="network"),
        pytest.param(asyncio.TimeoutError(), id="timeout"),
    ],
)
def test_failed_command_sync_does_not_stop_the_bot(
    sim: Sim, failure: Exception | None
) -> None:
    original = sim.discord.dispatch
    limits: list[tuple[str, float | None]] = []

    async def dispatch(method: str, url: Any, body: Any) -> tuple[int, Any]:
        if url.path.endswith(("/@me", "/commands")):
            limits.append((method, sim.bot.http.max_ratelimit_timeout))
        if method == "PUT" and url.path.endswith("/commands"):
            if failure is not None:
                raise failure
            return 403, {"code": 50001, "message": "Missing Access"}
        return await original(method, url, body)

    sim.monkeypatch.setattr(sim.discord, "dispatch", dispatch)
    target = start(sim)
    assert limits == [("GET", None), ("GET", None), ("PUT", 60.0)], f"limits were {limits}"
    errors = [record.getMessage() for record in sim.logged(logging.ERROR)]
    name = "Forbidden" if failure is None else type(failure).__name__
    assert len(errors) == 1, f"errors were {errors}"
    assert errors[0].startswith(f"Slash commands not synced: {name}"), f"errors were {errors}"
    sim.run_until(f"{DAY} 09:05")
    got = sim.discord.delivered(target, channel=CHANNEL)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times, expected 1"
    assert digest_times(sim)[0] in (NINE, f"{DAY} 09:01"), f"it left at {digest_times(sim)}"


def test_done_run_is_dated(sim: Sim) -> None:
    start(sim)
    sim.site.add(deal(2))
    sim.run_until(f"{DAY} 09:05")
    require(len(digest_times(sim)) == 1, f"digests left at {digest_times(sim)}")
    [(last_run,)] = sim.sql("SELECT last_run FROM category_configs WHERE id = 1")
    assert (last_run or "").startswith(f"{DAY} 08:0"), f"last_run in UTC is {last_run}"


def test_done_run_sums_the_deals_of_its_tries(sim: Sim) -> None:
    start(sim)
    for number in range(2, 13):
        sim.site.add(deal(number))
    original = sim.bot.http.send_message
    calls: list[int] = []

    def send_message(channel_id: int, *, params: Any) -> Any:
        if channel_id == CHANNEL:
            calls.append(channel_id)
            if len(calls) == 2:
                raise discord.RateLimited(1800)
        return original(channel_id, params=params)

    sim.monkeypatch.setattr(sim.bot.http, "send_message", send_message)
    sim.run_until(f"{DAY} 09:30")
    require(len(digest_times(sim)) == 2, f"messages left at {digest_times(sim)}")
    done = [r.getMessage() for r in sim.logged(logging.INFO) if "done," in r.getMessage()]
    assert done == [f"category:1: run of {NINE} done, 12 deals sent"], f"logged {done}"


def test_hanging_channels_do_not_starve_a_digest_waiting_for_its_group_feed(sim: Sim) -> None:
    sim.env["FLIGHT_SCHEDULE_HOUR"] = "23"
    boot(sim)
    screen = Deal(1400300, "Monitor Dell", published=f"{DAY} 07:00", groups=(MONITORS,))
    sim.site.add(screen)
    add_schedule(sim, f"{MONITORS} daily 08:30 <#{MONITOR_CHANNEL}>")
    for number, slug in enumerate(("meble", OTHER, "gadzety")):
        sim.site.add(
            Deal(
                1400400 + number, f"Okazja numer {number}", published=f"{DAY} 07:00",
                groups=(slug,)
            )
        )
        add_schedule(sim, f"{slug} daily 08:30 <#{CHANNEL}>")
    sim.site.fail(503, f"/rss/grupa/{MONITORS}")
    original = sim.discord.dispatch
    hung: list[datetime.datetime] = []

    async def dispatch(method: str, url: Any, body: Any) -> tuple[int, Any]:
        if (
            method == "POST"
            and url.path.endswith(f"/{CHANNEL}/messages")
            and isinstance(body, dict)
            and "nonce" in body
        ):
            hung.append(sim.now)
            await asyncio.sleep(300)
            raise asyncio.TimeoutError()
        return await original(method, url, body)

    sim.monkeypatch.setattr(sim.discord, "dispatch", dispatch)
    sim.run_until(f"{DAY} 08:44")
    sim.site.heal()
    sim.run_until(f"{DAY} 09:30")
    require(hung, "no send hanged")
    got = sim.discord.delivered(screen, channel=MONITOR_CHANNEL)
    assert len(got) == 1, f"the monitory digest came {len(got)} times"
    assert got[0].at < local(NINE), f"the monitory digest left at {got[0].at}"


def test_a_due_digest_goes_before_the_retry_of_another_one(sim: Sim) -> None:
    sim.env["FLIGHT_SCHEDULE_HOUR"] = "23"
    boot(sim, f"{DAY} 07:30")
    screen = Deal(1400500, "Monitor Dell", published=f"{DAY} 07:00", groups=(MONITORS,))
    lamp = Deal(1400501, "Lampa biurkowa", published=f"{DAY} 07:00", groups=(OTHER,))
    sim.site.add(screen, lamp)
    add_schedule(sim, f"{MONITORS} daily 08:00 <#{MONITOR_CHANNEL}>")
    add_schedule(sim, f"{OTHER} daily 09:00 <#{CHANNEL}>")
    async def read_groups(bot: Any) -> None:
        for slug in (MONITORS, OTHER):
            await bot.source.group(slug, for_digest=True)

    sim.call(read_groups)
    sim.site.fail(503, f"/rss/grupa/{MONITORS}")
    run_due = sim.bot.digests.run_due

    async def busy_around_nine() -> None:
        # both the retry and the new run are waiting when the bot goes on
        if not local(f"{DAY} 08:50") <= sim.now < local(f"{DAY} 09:05"):
            await run_due()

    sim.monkeypatch.setattr(sim.bot.digests, "run_due", busy_around_nine)
    sim.run_until(f"{DAY} 09:06")
    asked = [
        request.path_qs
        for request in sim.site.requests
        if request.path_qs.startswith("/rss/grupa/") and request.at >= local(f"{DAY} 08:50")
    ]
    assert asked == [f"/rss/grupa/{OTHER}", f"/rss/grupa/{MONITORS}"], f"the feeds were {asked}"
    assert len(sim.discord.delivered(lamp, channel=CHANNEL)) == 1


def test_another_group_feed_is_read_during_an_open_run(sim: Sim) -> None:
    boot(sim, f"{DAY} 08:00")
    stuck = deal(2, published=f"{DAY} 07:00")
    screen = Deal(1400900, "Monitor Dell", published=f"{DAY} 07:00", groups=(MONITORS,))
    sim.site.add(stuck, screen)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    add_schedule(sim, f"{MONITORS} daily 22:00 <#{MONITOR_CHANNEL}>")
    deals = [
        Deal(
            1500000 + index,
            f"Monitor {index}",
            published=(
                local(f"{DAY} 09:30") + datetime.timedelta(minutes=15 * index)
            ).strftime("%Y-%m-%d %H:%M"),
            groups=(MONITORS,),
            category="Elektronika",
        )
        for index in range(40)
    ]
    sim.site.add(*deals)
    sim.discord.fail("send", 503, channel=CHANNEL)
    sim.run_until(f"{DAY} 21:00")
    require("send" in sim.discord.fault_hits, "the planned send fault was never hit")
    assert not sim.discord.delivered(stuck, channel=CHANNEL), "the refused digest was sent"
    assert next_run(sim) == NINE, f"the refused run was closed at {next_run(sim)}"
    reads = [
        at
        for at in group_requests(sim, MONITORS, since=NINE)
        if at < local(f"{DAY} 22:00")
    ]
    assert len(reads) == 4, f"the other group feed was read at {reads}"
    gaps = [later - earlier for earlier, later in zip(reads, reads[1:], strict=False)]
    assert all(
        datetime.timedelta(hours=2, minutes=59)
        <= gap
        <= datetime.timedelta(hours=3, minutes=1, seconds=5)
        for gap in gaps
    ), f"gaps between the reads were {gaps}"
    sim.discord.heal()
    sim.run_until(f"{DAY} 23:00")
    got = [len(sim.discord.delivered(deal, channel=MONITOR_CHANNEL)) for deal in deals]
    assert got == [1] * 40, f"deals delivered: {got}"
    [first] = sim.discord.delivered(deals[0], channel=MONITOR_CHANNEL)
    assert local(f"{DAY} 22:00") <= first.at <= local(f"{DAY} 22:05"), f"sent at {first.at}"


def test_own_group_feed_is_read_while_discord_refuses_the_digest(sim: Sim) -> None:
    stuck = start(sim)
    deals = [
        Deal(
            1500000 + index,
            f"Procesor {index}",
            published=(
                local(f"{DAY} 09:30") + datetime.timedelta(minutes=15 * index)
            ).strftime("%Y-%m-%d %H:%M"),
            groups=(SLUG,),
            category="Elektronika",
        )
        for index in range(40)
    ]
    sim.site.add(*deals)
    sim.discord.fail("send", 503, channel=CHANNEL)
    sim.run_until(f"{DAY} 21:00")
    require(not sim.discord.delivered(stuck, channel=CHANNEL), "the digest was not refused")
    sim.discord.heal()
    sim.run_until(f"{NEXT_DAY} 09:20")
    got = [len(sim.discord.delivered(deal, channel=CHANNEL)) for deal in [stuck, *deals]]
    assert got == [1] * 41, f"deals delivered: {got}"
