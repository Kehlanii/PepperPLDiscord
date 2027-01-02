from __future__ import annotations

import datetime
import logging
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import discord
import pytest
from support.clock import WARSAW, local, real_connect
from support.pepper import Deal
from support.sim import Sim, require
from support.steps import add_schedule, newcomers, says_blocked_since

FLIGHTS = "bilety-lotnicze"
MONITORS = "monitory"
CHANNEL = 1001
FLIGHT_CHANNEL = 1002
DAY = "2027-01-12"
NEXT_DAY = "2027-01-13"
OUTAGE = re.compile(r"Group feeds blocked since \d{4}-\d\d-\d\d \d\d:\d\d")


def boot(sim: Sim, when: str = f"{DAY} 07:30", *, hour: int = 8) -> None:
    sim.env["FLIGHT_CHANNEL_ID"] = str(FLIGHT_CHANNEL)
    sim.env["FLIGHT_SCHEDULE_HOUR"] = str(hour)
    sim.boot(when)


def flight(number: int = 1, published: str = f"{DAY} 06:00", **more: Any) -> Deal:
    more.setdefault("groups", (FLIGHTS,))
    return Deal(1400000 + number, f"Lot numer {number}", published=published, **more)


def monitor(published: str = f"{DAY} 06:00") -> Deal:
    return Deal(1400900, "Monitor Dell", published=published, groups=(MONITORS,))


def offline_sql(sim: Sim, *statements: str) -> None:
    require(not sim.alive, "the bot still uses the database")
    conn = real_connect(str(sim.db_path))
    try:
        for statement in statements:
            conn.execute(statement)
        conn.commit()
    finally:
        conn.close()


def times(sim: Sim, channel: int = FLIGHT_CHANNEL) -> list[str]:
    return [
        message.at.astimezone(WARSAW).strftime("%m-%d %H:%M")
        for message in sim.discord.sent(channel=channel)
    ]


def counts(sim: Sim, *deals: Deal, channel: int = FLIGHT_CHANNEL) -> list[int]:
    return [len(sim.discord.delivered(deal, channel=channel)) for deal in deals]


def next_runs(sim: Sim) -> dict[str, str]:
    return {
        name: datetime.datetime.fromtimestamp(stamp, tz=WARSAW).strftime("%Y-%m-%d %H:%M")
        for name, stamp in sim.sql("SELECT digest, next_run FROM digest_runs")
    }


def group_requests(sim: Sim) -> list[datetime.datetime]:
    return [r.at for r in sim.site.requests if r.path_qs == f"/rss/grupa/{FLIGHTS}"]


def messages_of(sim: Sim, level: int, part: str = "") -> list[str]:
    return [r.getMessage() for r in sim.logged(level) if part in r.getMessage()]


def everything(sim: Sim) -> dict[str, list[tuple[Any, ...]]]:
    tables = [name for (name,) in sim.sql("SELECT name FROM sqlite_master WHERE type = 'table'")]
    require({"deliveries", "digest_runs", "source_state"} <= set(tables), f"tables: {tables}")
    return {name: sim.sql(f"SELECT * FROM {name}") for name in tables}  # noqa: S608


def ask(sim: Sim, way: str) -> str:
    """Calls for a flight report from the deals channel; returns the answers."""
    mark = len(sim.discord.messages)
    if way == "text":
        sim.say(2, "p fly", admin=True, channel=CHANNEL)
    else:
        require(sim.slash(2, "flynow", admin=True, channel=CHANNEL), "/flynow was not allowed")
    kinds = ("reply", "interaction")
    for _ in range(5):
        if any(m.kind in kinds for m in sim.discord.messages[mark:]):
            break
        sim.run_for(seconds=3)
    return "\n".join(m.text for m in sim.discord.messages[mark:] if m.kind in kinds)


def shown_in(way: str) -> int:
    return FLIGHT_CHANNEL if way == "text" else CHANNEL


# Runs


def test_flight_carried_over_from_the_old_bot_is_not_shown_again(sim: Sim) -> None:
    boot(sim, f"{DAY} 07:00")
    old, fresh = flight(1), flight(2)
    sim.site.add(old, fresh)
    sim.kill()
    offline_sql(
        sim,
        "DROP TABLE notices",
        "DROP TABLE digest_runs",
        "DROP TABLE deliveries",
        "DROP TABLE group_deals",
        "DROP TABLE group_feeds",
        "ALTER TABLE category_configs DROP COLUMN words",
        "PRAGMA user_version = 2",
        f"INSERT INTO sent_deals (deal_id, sent_at) VALUES ('{old.url}', '2027-01-11 08:00:00')",  # noqa: S608
    )
    sim.boot(f"{DAY} 07:30")
    require(sim.sql("PRAGMA user_version") == [(7,)], "the database was not upgraded")
    sim.run_until(f"{DAY} 09:00")
    assert counts(sim, old, fresh) == [0, 1], f"digests left at {times(sim)}"
    keys = sim.sql("SELECT recipient, state FROM deliveries ORDER BY thread_id")
    assert keys == [("flights", "sent"), ("flights", "sent")]


def test_changed_hour_plans_the_digest_again(sim: Sim) -> None:
    boot(sim, f"{DAY} 07:00", hour=8)
    first, second = flight(1), flight(2, f"{DAY} 09:00")
    sim.site.add(first)
    sim.run_until(f"{DAY} 08:30")
    assert times(sim) == ["01-12 08:00"]
    sim.site.add(second)
    boot(sim, f"{DAY} 10:00", hour=17)
    sim.run_until(f"{DAY} 17:10")
    assert times(sim) == ["01-12 08:00", "01-12 17:00"]
    assert counts(sim, first, second) == [1, 1]
    assert next_runs(sim) == {"flights": f"{NEXT_DAY} 17:00"}
    assert "Aktualizacja codzienna o 17:00" in sim.discord.sent(channel=FLIGHT_CHANNEL)[1].text


def test_hour_changed_before_the_first_run(sim: Sim) -> None:
    boot(sim, f"{DAY} 07:00", hour=8)
    sim.site.add(flight())
    boot(sim, f"{DAY} 07:10", hour=9)
    sim.run_until(f"{DAY} 10:00")
    assert times(sim) == ["01-12 09:00"]


def test_hour_changed_over_an_open_run_sends_the_deal_next_day(sim: Sim) -> None:
    boot(sim, f"{DAY} 07:30", hour=8)
    target = flight()
    sim.site.add(target)
    sim.discord.fail("send", 403, 50013, "Missing Permissions", channel=FLIGHT_CHANNEL)
    sim.run_until(f"{DAY} 08:30")
    require("send" in sim.discord.fault_hits, "the planned send fault was never hit")
    boot(sim, f"{DAY} 10:00", hour=9)
    sim.discord.heal()
    sim.run_until(f"{NEXT_DAY} 09:10")
    changed = messages_of(sim, logging.WARNING, "schedule changed")
    assert changed == [
        f"flights: the schedule changed, the open run of {DAY} 08:00 is dropped "
        "and its deals wait for the next one"
    ]
    assert times(sim) == ["01-13 09:00"]
    assert counts(sim, target) == [1]


@pytest.mark.parametrize(
    ("name", "text", "usable"),
    [
        ("FLIGHT_CHANNEL_ID", "abc", False),
        ("FLIGHT_CHANNEL_ID", "", False),
        ("FLIGHT_CHANNEL_ID", "0", False),
        ("FLIGHT_SCHEDULE_HOUR", "abc", False),
        ("FLIGHT_SCHEDULE_HOUR", "", True),
        ("FLIGHT_SCHEDULE_HOUR", "24", False),
        ("FLIGHT_SCHEDULE_HOUR", "25", False),
        ("FLIGHT_SCHEDULE_HOUR", "-1", False),
    ],
)
def test_bad_setting_costs_only_the_scheduled_flight_digest(
    sim: Sim, name: str, text: str, usable: bool
) -> None:
    sim.env["FLIGHT_CHANNEL_ID"] = str(FLIGHT_CHANNEL)
    sim.env[name] = text
    sim.boot(f"{DAY} 07:30")
    trip, screen = flight(), monitor()
    sim.site.add(trip, screen)
    add_schedule(sim, f"{MONITORS} daily 09:00 <#{CHANNEL}>")
    sim.run_until(f"{DAY} 09:20")
    assert times(sim, CHANNEL) == ["01-12 09:00"]
    assert counts(sim, screen, channel=CHANNEL) == [1]
    errors = messages_of(sim, logging.ERROR)
    if usable:
        assert errors == []
        assert next_runs(sim)["flights"].endswith(" 08:00")
        assert counts(sim, trip) == [1]
        return
    [error] = errors
    assert name in error, f"the error says {error!r}"
    assert repr(text) in error, f"the error says {error!r}"
    assert list(next_runs(sim)) == ["category:1"]
    assert counts(sim, trip) == [0]
    assert "✅ Wysłano raport lotniczy." in ask(sim, "slash")
    assert counts(sim, trip, channel=CHANNEL) == [1]
    answer = ask(sim, "text")
    if name == "FLIGHT_CHANNEL_ID":
        assert "Nie znaleziono kanału" in answer, f"the bot answered {answer!r}"
    else:
        [message] = sim.discord.sent(channel=FLIGHT_CHANNEL)
        assert message.shows(trip)
        assert "Aktualizacja" not in message.text, "the report names an hour that is not set"


def lose_flight_channel(sim: Sim) -> None:
    """Before the boot; after heal() the channel is found, though the guild does not list it."""
    original = sim.discord.guild_payload

    def guild_payload() -> dict[str, Any]:
        payload = original()
        payload["channels"] = [c for c in payload["channels"] if int(c["id"]) != FLIGHT_CHANNEL]
        return payload

    sim.monkeypatch.setattr(sim.discord, "guild_payload", guild_payload)
    sim.discord.fail("fetch_channel", 404, 10003, "Unknown Channel")


def test_unknown_flight_channel_for_a_day(sim: Sim) -> None:
    lose_flight_channel(sim)
    boot(sim)
    first, second = flight(1), flight(2, f"{NEXT_DAY} 06:00")
    sim.site.add(first, monitor())
    add_schedule(sim, f"{MONITORS} daily 09:00 <#{CHANNEL}>")
    warning = f"Flight channel {FLIGHT_CHANNEL} not found"
    sim.run_until(f"{DAY} 12:00")
    assert messages_of(sim, logging.WARNING, warning) == [warning]
    sim.boot(f"{DAY} 12:01")
    sim.run_until(f"{DAY} 22:00")
    assert messages_of(sim, logging.WARNING, warning) == [warning]
    assert next_runs(sim)["flights"] == f"{DAY} 08:00", "the run was closed"
    sim.site.add(second, Deal(1400901, "Monitor LG", published=f"{NEXT_DAY} 06:00",
                              groups=(MONITORS,)))
    sim.boot(f"{NEXT_DAY} 07:30")
    sim.run_until(f"{NEXT_DAY} 12:00")
    assert messages_of(sim, logging.WARNING, warning) == [warning] * 2
    assert times(sim, CHANNEL) == ["01-12 09:00", "01-13 09:00"]
    assert times(sim) == []
    sim.discord.heal()
    sim.run_until(f"{NEXT_DAY} 12:20")
    assert counts(sim, first, second) == [1, 1], f"digests left at {times(sim)}"
    assert next_runs(sim)["flights"] == "2027-01-14 08:00"


def test_second_unknown_flight_channel_is_reported_once(sim: Sim) -> None:
    sim.env["FLIGHT_CHANNEL_ID"] = "5555"
    sim.env["FLIGHT_SCHEDULE_HOUR"] = "8"
    sim.discord.fail("fetch_channel", 404, 10003, "Unknown Channel")
    sim.boot(f"{DAY} 07:30")
    target = flight()
    sim.site.add(target)
    sim.run_until(f"{DAY} 09:50")
    sim.env["FLIGHT_CHANNEL_ID"] = "6666"
    sim.boot(f"{DAY} 10:00")
    sim.run_until(f"{DAY} 10:30")
    assert messages_of(sim, logging.WARNING, "Flight channel") == [
        "Flight channel 5555 not found",
        "Flight channel 6666 not found",
    ]


def test_title_has_the_polish_date(sim: Sim) -> None:
    boot(sim, f"{DAY} 23:00", hour=0)
    sim.site.add(flight())
    sim.kill()
    os.environ["TZ"] = "UTC"
    time.tzset()
    sim.boot(f"{NEXT_DAY} 00:30")
    require(str(datetime.date.today()) == DAY, "the server clock is not in UTC")
    sim.run_until(f"{NEXT_DAY} 00:40")
    [message] = sim.discord.sent(channel=FLIGHT_CHANNEL)
    [embed] = message.embeds
    assert embed["title"] == f"✈️ Dzienny Raport Lotniczy - {NEXT_DAY}"
    assert embed["footer"]["text"] == "Pepper.pl Bot • Aktualizacja codzienna o 00:00"


def test_restarts_of_an_open_flight_run_do_not_ask_the_group_feed_again(sim: Sim) -> None:
    boot(sim)
    target = flight(1, feed_from="2028-01-01 00:00")
    sim.site.add(target)
    sim.call(lambda bot: bot.source.group(FLIGHTS, for_digest=True))
    sim.site.fail(503, f"/rss/grupa/{FLIGHTS}")
    sim.run_until(f"{DAY} 08:02")
    eight = local(f"{DAY} 08:00")
    asked = [at for at in group_requests(sim) if at >= eight]
    require(len(asked) == 1, f"the group feed was asked at {asked}")
    for _ in range(5):
        sim.boot(sim.now + datetime.timedelta(minutes=1))
        sim.run_for(minutes=1)
    assert [at for at in group_requests(sim) if at >= eight] == asked, (
        f"the group feed was asked at {group_requests(sim)}"
    )
    sim.site.heal()
    sim.run_until(f"{DAY} 08:30")
    assert counts(sim, target) == [1]


def test_flight_run_writes_nothing_about_categories(sim: Sim) -> None:
    boot(sim)
    target = flight()
    sim.site.add(target)
    sim.run_until(f"{DAY} 09:00")
    assert counts(sim, target) == [1]
    assert sim.sql("SELECT * FROM category_stats") == []
    assert messages_of(sim, logging.WARNING) == []


def test_category_digest_of_the_same_group_is_another_digest(sim: Sim) -> None:
    boot(sim)
    group_deal, feed = flight(1), flight(2, groups=(), category="Podróże")
    sim.site.add(group_deal, feed)
    add_schedule(sim, f"{FLIGHTS} daily 09:00 <#{CHANNEL}>")
    sim.run_until(f"{DAY} 08:50")
    assert counts(sim, group_deal, feed) == [1, 1]
    assert sim.sql("SELECT last_run FROM category_configs") == [(None,)]
    sim.run_until(f"{DAY} 09:20")
    sim.skip_to(f"{NEXT_DAY} 07:50")
    sim.run_until(f"{NEXT_DAY} 09:20")
    assert counts(sim, group_deal, feed) == [1, 1]
    assert counts(sim, group_deal, feed, channel=CHANNEL) == [1, 1]
    assert times(sim) == ["01-12 08:00"]
    assert times(sim, CHANNEL) == ["01-12 09:00"]


def test_flight_digest_runs_beside_a_paused_category_of_the_same_slug(sim: Sim) -> None:
    boot(sim)
    target = flight()
    sim.site.add(target)
    add_schedule(sim, f"{FLIGHTS} daily 08:00 <#{CHANNEL}>")
    sim.say(2, f"p cat pause:{FLIGHTS}", admin=True)
    sim.run_until(f"{DAY} 09:00")
    assert times(sim) == ["01-12 08:00"]
    assert times(sim, CHANNEL) == []
    assert counts(sim, target) == [1]


def test_ten_refused_flight_days_leave_the_last_seven(sim: Sim) -> None:
    boot(sim)
    deals = [
        flight(day - 11, f"2027-01-{day} 07:10", groups=(), category="Podróże")
        for day in range(12, 22)
    ]
    sim.site.add(*deals)
    sim.discord.fail("send", 403, 50013, "Missing Permissions", channel=FLIGHT_CHANNEL)
    for day in range(12, 22):
        if day > 12:
            sim.skip_to(f"2027-01-{day} 07:50")
        sim.run_until(f"2027-01-{day} 08:05")
    require("send" in sim.discord.fault_hits, "the planned send fault was never hit")
    require(not sim.discord.sent(channel=FLIGHT_CHANNEL), "a refused digest was sent")
    sim.discord.heal()
    sim.run_until("2027-01-21 08:25")
    assert counts(sim, *deals) == [0] * 3 + [1] * 7
    expired = [
        len(messages_of(sim, logging.INFO, f"deal {deal.id} expired for flights"))
        for deal in deals
    ]
    assert expired == [1] * 3 + [0] * 7


def test_covered_is_stored_for_flights_and_a_feed_deal_survives_a_long_break(sim: Sim) -> None:
    boot(sim, f"{DAY} 07:00")
    sim.site.add(flight(2, f"{DAY} 06:00"))
    target = flight(1, f"{DAY} 10:00", groups=(), category="Podróże")
    sim.site.add(target)
    sim.run_until(f"{DAY} 08:10")
    [(stamp,)] = sim.sql("SELECT covered FROM digest_runs WHERE digest = 'flights'")
    assert stamp is not None, "a finished flight run stored no covered time"
    at = datetime.datetime.fromtimestamp(stamp, tz=WARSAW).strftime("%Y-%m-%d %H:%M")
    assert at == f"{DAY} 08:00"
    sim.run_until(f"{DAY} 10:40")
    require(
        sim.sql("SELECT 1 FROM feed_deals WHERE thread_id = ?", target.id),
        "the feed was not read before the break",
    )
    now = sim.now.astimezone(WARSAW).strftime("%Y-%m-%d %H:%M")
    sim.site.add(*newcomers(30, now))
    sim.skip_to("2027-01-24 12:00")
    sim.run_for(minutes=30)
    assert counts(sim, target) == [1]


# Commands


@pytest.mark.parametrize("way", ["text", "slash"])
def test_manual_report_shows_feed_deals_while_group_feeds_are_blocked(sim: Sim, way: str) -> None:
    boot(sim, f"{DAY} 10:00")
    target = flight(1, f"{DAY} 09:00")
    sim.site.add(target)
    sim.site.fail(403, "/rss/grupa")
    sim.run_until(f"{DAY} 10:20")
    with pytest.raises(Exception, match="group feeds blocked"):
        sim.call(lambda bot: bot.source.group(FLIGHTS))
    [asked] = group_requests(sim)
    sim.run_until(f"{DAY} 11:55")
    requests_before = len(group_requests(sim))
    before = everything(sim)
    answer = ask(sim, way)
    assert everything(sim) == before
    assert len(group_requests(sim)) == requests_before, "a manual run asked a blocked group feed"
    [message] = [m for m in sim.discord.sent() if m.shows(target)]
    assert message.channel_id == shown_in(way), f"it went to channel {message.channel_id}"
    assert says_blocked_since(message.text, asked), f"the report says {message.text!r}"
    assert ("✅ Wysłano raport lotniczy." in answer) == (way == "slash")
    assert "❌" not in answer, f"the bot answered {answer!r}"
    sim.skip_to(f"{NEXT_DAY} 07:50")
    before_run = counts(sim, target)[0]
    sim.run_until(f"{NEXT_DAY} 08:10")
    assert counts(sim, target) == [before_run + 1], "the manual report counted as a delivery"


@pytest.mark.parametrize("way", ["text", "slash"])
def test_manual_report_shows_the_ten_newest_deals(sim: Sim, way: str) -> None:
    boot(sim, f"{DAY} 10:00")
    deals = [
        flight(
            number,
            published=(datetime.datetime(2027, 1, 12, 6, 0)
                       + datetime.timedelta(minutes=number)).strftime("%Y-%m-%d %H:%M"),
            temperature=200 - number,
        )
        for number in range(1, 14)
    ]
    sim.site.add(*deals)
    before = everything(sim)["deliveries"]
    ask(sim, way)
    [message] = sim.discord.sent(channel=shown_in(way))
    assert "Znaleziono **10** okazji." in message.text
    assert [message.shows(deal) for deal in deals] == [False] * 3 + [True] * 10
    assert everything(sim)["deliveries"] == before == []


@pytest.mark.parametrize("way", ["text", "slash"])
@pytest.mark.parametrize("fault", ["blocked", "none", "crash"])
def test_manual_report_says_why_nothing_was_sent(sim: Sim, way: str, fault: str) -> None:
    boot(sim, f"{DAY} 10:00")
    if fault == "blocked":
        sim.site.fail(403, "/rss/grupa")
    elif fault == "crash":

        async def broken() -> None:
            raise RuntimeError("no preview")

        sim.monkeypatch.setattr(sim.bot.digests, "preview_flights", broken)
    answer = ask(sim, way)
    if fault == "crash":
        assert "⚠️ Błąd: no preview" in answer, f"the bot answered {answer!r}"
        return
    assert "🤷 Brak okazji lotniczych." in answer, f"the bot answered {answer!r}"
    assert bool(OUTAGE.search(answer)) == (fault == "blocked"), f"the bot answered {answer!r}"
    assert times(sim, shown_in(way)) == []


def test_text_command_says_that_the_channel_is_unknown(sim: Sim) -> None:
    lose_flight_channel(sim)
    boot(sim, f"{DAY} 10:00")
    sim.site.add(flight())
    assert "⚠️ Nie znaleziono kanału lotniczego." in ask(sim, "text")
    sim.discord.heal()
    ask(sim, "text")
    assert counts(sim, flight()) == [1], "a channel missing from the cache was not looked up"


def test_fly_command_asks_a_down_flight_group_feed_once_and_answers(sim: Sim) -> None:
    boot(sim, f"{DAY} 10:00")
    sim.site.fail(503, f"/rss/grupa/{FLIGHTS}")
    answer = ask(sim, "text")
    assert len(group_requests(sim)) == 1, f"the group feed was asked at {group_requests(sim)}"
    assert "🤷 Brak okazji lotniczych." in answer, f"the bot answered {answer!r}"
    assert "❌ Błąd: Group feeds down since" in answer, f"the bot answered {answer!r}"


class _AdminAuthor(discord.Member):
    def __init__(self) -> None:
        pass

    @property
    def guild_permissions(self) -> discord.Permissions:
        return discord.Permissions(administrator=True)


class _ForeignGuild:
    def __init__(self, guild_id: int) -> None:
        self.id = guild_id


class _ForeignMessage:
    def __init__(self, guild_id: int) -> None:
        self.guild = _ForeignGuild(guild_id)
        self.author = _AdminAuthor()
        self.replies: list[tuple[str, float | None]] = []
        self.deleted = False

    async def reply(self, content: str, *, delete_after: float | None = None) -> None:
        self.replies.append((content, delete_after))

    async def delete(self) -> None:
        self.deleted = True


def test_fly_from_another_guild_posts_nothing(sim: Sim) -> None:
    boot(sim, f"{DAY} 10:00")
    target = flight()
    sim.site.add(target)
    message = _ForeignMessage(guild_id=999)
    requests_before = len(sim.site.requests)
    sim.call(lambda bot: bot.get_cog("FlightsCog").handle_fly(message))
    assert message.replies == [
        ("⚡ Triggering flight deals...", 5),
        ("⚠️ Nie znaleziono kanału lotniczego.", 15),
    ], f"the person got {message.replies}"
    assert len(sim.site.requests) == requests_before, (
        "the site was asked: "
        f"{[(r.path_qs, r.status) for r in sim.site.requests[requests_before:]]}"
    )
    assert not sim.discord.sent(channel=FLIGHT_CHANNEL), "a flight report was posted"
    assert message.deleted, "the command message was not deleted"
    answer = ask(sim, "text")
    assert "Nie znaleziono kanału" not in answer, f"the admin got {answer!r}"
    assert counts(sim, target) == [1], f"digests left at {times(sim)}"


def test_config_import_reads_no_env_file(tmp_path: Path) -> None:
    folder = tmp_path / "app"
    folder.mkdir()
    shutil.copytree(
        Path(__file__).resolve().parents[1] / "utils",
        folder / "utils",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    (folder / ".env").write_text("FLIGHT_SCHEDULE_HOUR=17\n", encoding="utf-8")
    env = {key: value for key, value in os.environ.items() if not key.startswith("FLIGHT_")}
    env["PYTHONPATH"] = str(folder)
    code = "import utils.config; print(utils.config.Config.FLIGHT_SCHEDULE_HOUR)"
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code],
        cwd=folder,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == "8", f"the import printed {result.stdout.strip()!r}"
