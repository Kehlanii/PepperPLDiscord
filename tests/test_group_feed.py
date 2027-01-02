from __future__ import annotations

import asyncio
import datetime
import logging
import sqlite3
import sys
from pathlib import Path
from typing import Any, cast

import aiosqlite
import pytest
from aiohttp.helpers import sentinel
from support.clock import local
from support.discord_api import OWNER_USER_ID
from support.pepper import Deal
from support.sim import Sim, require
from support.steps import add_schedule, watch, words_option

from utils.migrations import MIGRATIONS, migrate

SLUG = "podzespoly-komputerowe"
OTHER = "gry"
CHANNEL = 1001
FLIGHT_CHANNEL = 1002
DAY = "2027-01-12"
NEXT_DAY = "2027-01-13"
OLD_PUBLISHED = "2027-01-01 08:00"
FUTURE_FEED = "2027-02-01 00:00"


def boot(sim: Sim, when: str = f"{DAY} 08:30") -> None:
    sim.env["FLIGHT_CHANNEL_ID"] = str(FLIGHT_CHANNEL)
    sim.boot(when)


def placeholder(deal_id: int, slug: str = SLUG) -> Deal:
    return Deal(
        deal_id, "Stary fotel", published=OLD_PUBLISHED, groups=(slug,),
        feed_from=FUTURE_FEED,
    )


def group_deal(deal_id: int, title: str, *, published: str, slug: str = SLUG) -> Deal:
    return Deal(
        deal_id, title, published=published, groups=(slug,), category="Elektronika",
        feed_from=FUTURE_FEED,
    )


def counts(sim: Sim, *deals: Deal, channel: int = CHANNEL) -> list[int]:
    return [len(sim.discord.delivered(deal, channel=channel)) for deal in deals]


def unknown_group(sim: Sim) -> Any:
    return cast(Any, sys.modules["utils.source"]).UnknownGroup


def redirect_path(
    sim: Sim, path: str, location: str
) -> list[tuple[str, datetime.datetime]]:
    original = sim.site.handle
    seen: list[tuple[str, datetime.datetime]] = []

    async def handle(
        session: Any, method: str, url: Any, timeout: Any = sentinel
    ) -> tuple[int, bytes, dict[str, str]]:
        seen.append((url.path, sim.now))
        if url.path == path:
            return 301, b"", {"Location": location}
        result: tuple[int, bytes, dict[str, str]] = await original(
            session, method, url, timeout
        )
        return result

    sim.monkeypatch.setattr(sim.site, "handle", handle)
    return seen


def shifts(requests: list[Any]) -> list[datetime.timedelta]:
    return [
        requests[index + 1].at - requests[index].at
        for index in range(len(requests) - 1)
    ]


def test_group_digest_without_words_delivers_once(sim: Sim) -> None:
    boot(sim)
    sim.site.add(placeholder(1600000))
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    deal = group_deal(1600001, "Nowy monitor", published=f"{DAY} 08:45")
    sim.site.add(deal)
    sim.run_until(f"{DAY} 09:10")
    assert counts(sim, deal) == [1], f"deliveries on the first day: {counts(sim, deal)}"
    sim.run_until(f"{NEXT_DAY} 09:10")
    assert counts(sim, deal) == [1], f"deliveries after the next day: {counts(sim, deal)}"


def test_reads_between_runs_keep_deals_that_left_the_group_feed(sim: Sim) -> None:
    boot(sim, f"{DAY} 12:00")
    sim.site.add(placeholder(1600000))
    start = local(f"{DAY} 13:00")
    deals = [
        group_deal(
            1610000 + index,
            f"Okazja {index}",
            published=(start + datetime.timedelta(minutes=30 * index)).strftime(
                "%Y-%m-%d %H:%M"
            ),
        )
        for index in range(40)
    ]
    sim.site.add(*deals)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    sim.run_until(f"{NEXT_DAY} 09:10")
    got = counts(sim, *deals)
    missing = [deal.id for deal, count in zip(deals, got, strict=True) if count != 1]
    assert not missing, f"deals not delivered exactly once: {missing}; counts {got}"


@pytest.mark.parametrize("days", [1, 3], ids=["one-day", "three-days"])
def test_refused_group_feed_keeps_runs_and_alerts_going(sim: Sim, days: int) -> None:
    boot(sim)
    old = group_deal(1620001, "Monitor Dell", published=f"{DAY} 08:00")
    feed_deal = Deal(
        1620100, "Procesor Ryzen 7", published=f"{DAY} 08:45", groups=(),
        category="Elektronika",
    )
    during = group_deal(1620002, "Nowy monitor", published=f"{DAY} 10:00")
    sim.site.add(old, feed_deal, during)
    watch(sim, "ryzen")
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    sim.run_until(f"{DAY} 08:50")
    sim.site.fail(403, "/rss/grupa")
    sim.run_until(f"{DAY} 09:10")
    assert counts(sim, old) == [1], f"earlier deals delivered: {counts(sim, old)}"
    messages = sim.discord.delivered(old, channel=CHANNEL)
    text = "\n".join(message.text for message in messages)
    assert "Group feeds blocked since" in text, f"digest text: {text!r}"
    assert "their deals follow when they answer." in text, f"digest text: {text!r}"
    assert len(sim.discord.delivered(feed_deal, user=2)) == 1, (
        "an alert from the main feed did not arrive while the group feed was refused"
    )
    sim.run_until(f"{DAY} 10:20")
    assert counts(sim, during) == [0], (
        f"a deal posted during the refusal arrived early: {counts(sim, during)}"
    )
    heal_at = (local(f"{DAY} 07:50") + datetime.timedelta(days=days))
    heal = heal_at.strftime("%Y-%m-%d %H:%M")
    sim.run_until(heal)
    sim.site.heal()
    after = (heal_at + datetime.timedelta(hours=2)).strftime("%Y-%m-%d %H:%M")
    sim.run_until(after)
    assert counts(sim, during) == [1], (
        f"a deal posted during the refusal after {days} day(s): {counts(sim, during)}"
    )
    assert counts(sim, old) == [1], f"earlier deals repeated: {counts(sim, old)}"


def test_group_requests_are_rare_and_spaced(sim: Sim) -> None:
    boot(sim, f"{DAY} 09:10")
    for slug, base in ((SLUG, 1630000), (OTHER, 1631000)):
        sim.site.add(placeholder(base, slug))
        add_schedule(sim, f"{slug} daily 09:00 <#{CHANNEL}>")
    mark = len(sim.site.requests)
    sim.run_until(f"{NEXT_DAY} 09:10")
    requests = sim.site.requests[mark:]
    per_group: dict[str, int] = {}
    for request in requests:
        path = request.path_qs.split("?", 1)[0]
        require(
            not path.startswith("/grupa"),
            f"a web page request was made: {path}",
        )
        if path.startswith("/rss/grupa/"):
            slug = path[len("/rss/grupa/") :]
            per_group[slug] = per_group.get(slug, 0) + 1
    for slug in (SLUG, OTHER):
        count = per_group.get(slug, 0)
        assert count <= 9, f"{count} requests for {slug} during an idle day: {per_group}"

    outage = sim.now
    sim.site.fail(403, "/rss/grupa")
    sim.run_until(f"{NEXT_DAY} 13:20")
    refused = [
        request
        for request in sim.site.requests
        if request.at >= outage and request.path_qs.startswith("/rss/grupa")
    ]
    require(refused, "the group feed was never refused")
    assert len(refused) <= 5, (
        f"{len(refused)} group requests in four hours of refusal: "
        f"{[request.at.strftime('%H:%M:%S') for request in refused]}"
    )
    for gap in shifts(refused):
        assert gap >= datetime.timedelta(minutes=59), (
            f"refused group requests were {gap.total_seconds():.0f} s apart"
        )
    all_requests = sim.site.requests[mark:]
    for gap in shifts(all_requests):
        assert gap >= datetime.timedelta(seconds=2.99), (
            f"two Pepper requests were {gap.total_seconds():.2f} s apart"
        )


def test_unknown_group_and_foreign_redirect_deliver_nothing(sim: Sim) -> None:
    boot(sim)
    gone = placeholder(1640000, "znika")
    moved = placeholder(1640001, "przekierowanie")
    sim.site.add(gone, moved)
    add_schedule(sim, "znika daily 09:00 <#1001>")
    add_schedule(sim, "przekierowanie daily 09:00 <#1001>")
    sim.site.remove(gone)
    seen = redirect_path(
        sim, "/rss/grupa/przekierowanie", "https://www.pepper.pl/rss/wszystkie"
    )
    with pytest.raises(unknown_group(sim)):
        sim.call(lambda bot: bot.source.group("nie-ma"))
    mark = len(seen)
    with pytest.raises(unknown_group(sim)):
        sim.call(lambda bot: bot.source.group("przekierowanie", for_digest=True))
    paths = [path for path, _ in seen[mark:]]
    assert paths == ["/rss/grupa/przekierowanie"], (
        f"requests around the redirect were {paths}"
    )
    sim.run_until(f"{DAY} 09:10")
    sent = sim.discord.sent(channel=CHANNEL)
    assert len(sent) == 2, f"{len(sent)} digest messages for unknown groups: {sent[:2]}"
    texts = [message.text for message in sent]
    for slug, text in zip(("znika", "przekierowanie"), texts, strict=True):
        assert f"📂 {slug}" in text, f"digest text: {text!r}"
        assert "Pepper.pl has no feed for this group" in text, f"digest text: {text!r}"
        assert "nothing to show" in text, f"digest text: {text!r}"
    warnings = [record.getMessage() for record in sim.logged("WARNING")]
    for slug in ("znika", "przekierowanie"):
        assert any(slug in message and "has no feed" in message for message in warnings), (
            f"no unknown-group warning for {slug}: {warnings}"
        )


def test_group_feed_gap_is_logged_after_a_later_read(sim: Sim) -> None:
    boot(sim, f"{DAY} 08:00")
    first = group_deal(1650001, "Pierwszy", published=f"{DAY} 07:00")
    sim.site.add(first)
    mark = len(sim.logs)
    sim.call(lambda bot: bot.source.group(SLUG, for_digest=True))
    early = [
        record for record in sim.logged("WARNING", since=mark)
        if "group feed" in record.getMessage() and "gap" in record.getMessage()
    ]
    assert not early, f"a gap was logged on the first read: {[r.getMessage() for r in early]}"
    sim.site.remove(first)
    newer = [
        group_deal(1650100 + index, f"Nowy {index}", published=f"{DAY} 08:00")
        for index in range(5)
    ]
    sim.site.add(*newer)
    sim.run_for(seconds=5)
    mark = len(sim.logs)
    sim.call(lambda bot: bot.source.group(SLUG, for_digest=True))
    gaps = [
        record for record in sim.logged("WARNING", since=mark)
        if "group feed" in record.getMessage() and "gap" in record.getMessage()
    ]
    assert len(gaps) == 1, f"gap warnings: {[r.getMessage() for r in gaps]}"
    assert gaps[0].levelno == logging.WARNING, f"gap level: {gaps[0].levelno}"
    message = gaps[0].getMessage()
    assert SLUG in message, f"gap warning: {message!r}"
    assert "deals may have been missed" in message, f"gap warning: {message!r}"


def test_group_only_deal_reaches_a_matching_alert_once(sim: Sim) -> None:
    boot(sim, f"{DAY} 08:00")
    watch(sim, "ryzen")
    deal = Deal(
        1660001, "Procesor Ryzen 7", published=f"{DAY} 07:00", groups=(SLUG,),
        feed_from=FUTURE_FEED,
    )
    sim.site.add(deal)
    sim.call(lambda bot: bot.source.group(SLUG, for_digest=True))
    sim.run_until(f"{DAY} 09:00")
    assert len(sim.discord.delivered(deal, user=2)) == 1, (
        "the group-only deal did not reach the alert"
    )
    sim.run_for(hours=1)
    sim.call(lambda bot: bot.source.group(SLUG, for_digest=True))
    sim.run_until(f"{DAY} 10:30")
    assert len(sim.discord.delivered(deal, user=2)) == 1, (
        "the group-only deal reached the alert twice"
    )


EMPTY_FEED = '<?xml version="1.0"?><rss><channel><title>Pepper.pl</title></channel></rss>'


def test_a_refused_group_does_not_starve_the_other_one(sim: Sim) -> None:
    boot(sim, f"{DAY} 08:30")
    sim.site.add(placeholder(1700000, OTHER), placeholder(1700001, SLUG))
    add_schedule(sim, f"{OTHER} daily 09:00 <#{CHANNEL}>")
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    sim.site.fail(403, f"/rss/grupa/{OTHER}")
    deals: list[tuple[str, Deal]] = []
    for number in range(4):
        day = (local(f"{DAY} 08:00") + datetime.timedelta(days=number)).strftime(
            "%Y-%m-%d"
        )
        sim.run_until(f"{day} 08:40")
        deal = group_deal(
            1700100 + number, f"Nowy monitor {number}", published=f"{day} 08:45"
        )
        sim.site.add(deal)
        deals.append((day, deal))
        sim.run_until(f"{day} 10:30")
    for day, deal in deals:
        got = sim.discord.delivered(deal, channel=CHANNEL)
        assert len(got) == 1, f"deal {deal.id} on {day} delivered {len(got)} times"
        start = local(f"{day} 09:00")
        assert start <= got[0].at <= start + datetime.timedelta(minutes=90), (
            f"deal {deal.id} arrived at {got[0].at}, after the run of {day}"
        )


@pytest.mark.parametrize(
    "schedule", ["daily 09:00", "weekly 09:00 tuesday"], ids=["daily", "weekly"]
)
def test_group_feed_refusal_between_runs_keeps_the_deal_for_the_morning(
    sim: Sim, schedule: str
) -> None:
    boot(sim, f"{DAY} 08:14")
    sim.site.add(placeholder(1710000))
    add_schedule(sim, f"{SLUG} {schedule} <#{CHANNEL}>")
    deal = group_deal(1710001, "Nowy monitor", published=f"{DAY} 08:30")
    sim.site.add(deal)
    sim.site.fail(403, f"/rss/grupa/{SLUG}")
    sim.run_until(f"{DAY} 08:40")
    refused = [
        request for request in sim.site.requests
        if request.path_qs == f"/rss/grupa/{SLUG}" and request.status == 403
    ]
    require(refused, "the group feed was not refused between runs")
    first = refused[0].at
    assert local(f"{DAY} 08:14") <= first <= local(f"{DAY} 08:16"), (
        f"the between-runs refusal came at {first}"
    )
    sim.site.heal()
    sim.run_until(f"{DAY} 12:00")
    got = sim.discord.delivered(deal, channel=CHANNEL)
    assert len(got) == 1, f"deal {deal.id} delivered {len(got)} times"
    assert local(f"{DAY} 09:00") <= got[0].at <= local(f"{DAY} 12:00"), (
        f"the deal arrived at {got[0].at}"
    )


def test_words_given_during_a_long_refusal_keep_the_group_deal(sim: Sim) -> None:
    boot(sim, f"{DAY} 08:30")
    sim.site.add(placeholder(1720000))
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    deal = group_deal(1720001, "Monitor Dell", published=f"{DAY} 10:30")
    sim.site.add(deal)
    sim.site.fail(403, "/rss/grupa")
    sim.run_until(f"{DAY} 11:00")
    sim.say(2, f"p cat words:{SLUG} zasilacz", admin=True)
    sim.run_until("2027-01-14 08:30")
    assert counts(sim, deal) == [0], "the refused deal arrived early"
    sim.site.heal()
    sim.run_until("2027-01-14 11:00")
    assert counts(sim, deal) == [1], f"deliveries after the refusal: {counts(sim, deal)}"


def test_unknown_group_returns_with_the_deal_of_the_first_day(sim: Sim) -> None:
    boot(sim, f"{DAY} 08:30")
    old = placeholder(1730000)
    sim.site.add(old)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    sim.site.remove(old)
    told: list[int] = []
    for number in range(3):
        day = (local(f"{DAY} 08:00") + datetime.timedelta(days=number)).strftime(
            "%Y-%m-%d"
        )
        sim.run_until(f"{day} 09:20")
        told.append(len(sim.discord.sent(channel=CHANNEL)))
    assert told == [1, 2, 3], f"announcements after each run: {told}"
    deal = group_deal(1730001, "Monitor Dell", published=f"{DAY} 10:00")
    sim.site.add(deal)
    sim.run_until("2027-01-15 09:20")
    got = sim.discord.delivered(deal, channel=CHANNEL)
    assert len(got) == 1, f"deal {deal.id} delivered {len(got)} times"
    notes = [
        message for message in sim.discord.sent(channel=CHANNEL)
        if "Pepper.pl has no feed for this group" in message.text
    ]
    assert len(notes) == 3, f"{len(notes)} unknown-group announcements"


def test_an_empty_group_feed_is_not_an_outage(sim: Sim) -> None:
    boot(sim, f"{DAY} 08:00")
    sim.site.add(placeholder(1740000, SLUG), placeholder(1740001, OTHER))
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    add_schedule(sim, f"{OTHER} daily 09:00 <#{CHANNEL}>")
    sim.site.replace(
        EMPTY_FEED, f"/rss/grupa/{OTHER}", content_type="text/xml; charset=utf-8"
    )
    mark = len(sim.site.requests)
    sim.run_until(f"{NEXT_DAY} 06:00")
    assert not sim.discord.sent(user=OWNER_USER_ID), "the owner was told about an empty feed"
    asked = [
        request for request in sim.site.requests[mark:]
        if request.path_qs == f"/rss/grupa/{OTHER}"
    ]
    assert len(asked) <= 9, f"{len(asked)} requests for the empty group in 22 hours"


def test_a_group_that_loses_its_deals_becomes_unreadable(sim: Sim) -> None:
    boot(sim, f"{DAY} 08:30")
    sim.site.add(placeholder(1750000))
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    sim.run_until(f"{DAY} 09:20")
    stored = sim.sql("SELECT 1 FROM group_deals WHERE slug = ?", SLUG)
    require(stored, "the group feed stored no deal")
    mark = len(sim.logs)
    sim.site.replace(
        EMPTY_FEED, f"/rss/grupa/{SLUG}", content_type="text/xml; charset=utf-8"
    )
    sim.run_until(f"{DAY} 12:30")
    errors = [
        record.getMessage() for record in sim.logged(logging.ERROR, since=mark)
        if record.name == "PepperBot.Source"
    ]
    assert any("unreadable" in message and "no items" in message for message in errors), (
        f"source errors after the feed turned empty: {errors}"
    )


def test_group_feed_errors_are_at_least_fourteen_minutes_apart(sim: Sim) -> None:
    boot(sim, f"{DAY} 07:30")
    sim.site.add(placeholder(1760000))
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    sim.run_until(f"{DAY} 08:00")
    sim.site.fail(503, f"/rss/grupa/{SLUG}")
    mark = len(sim.site.requests)
    sim.run_until(f"{DAY} 13:00")
    asked = [
        request for request in sim.site.requests[mark:]
        if request.path_qs == f"/rss/grupa/{SLUG}"
    ]
    require(len(asked) >= 15, f"the broken group feed was asked only {len(asked)} times")
    for gap in shifts(asked):
        assert gap >= datetime.timedelta(minutes=14), (
            f"two group feed requests were {gap.total_seconds():.0f} s apart"
        )


def test_main_feed_deals_after_the_run_wait_for_the_next_one(sim: Sim) -> None:
    boot(sim, f"{DAY} 08:30")
    sim.site.add(placeholder(1770000))
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}> {words_option('zasilacz')}")
    after_one = Deal(
        1770001, "Zasilacz 750W", published=f"{DAY} 10:00", groups=(),
        category="Elektronika",
    )
    after_two = Deal(
        1770002, "Zasilacz 600W", published=f"{DAY} 12:00", groups=(),
        category="Elektronika",
    )
    sim.site.add(after_one, after_two)
    sim.run_until(f"{DAY} 08:50")
    sim.site.fail(403, "/rss/grupa")
    sim.run_until(f"{DAY} 14:50")
    sim.site.heal()
    sim.run_until(f"{DAY} 17:00")
    assert counts(sim, after_one, after_two) == [0, 0], (
        f"deals posted after the run started arrived early: "
        f"{counts(sim, after_one, after_two)}"
    )
    sim.run_until(f"{NEXT_DAY} 09:20")
    assert counts(sim, after_one, after_two) == [1, 1], (
        f"deals after the next run: {counts(sim, after_one, after_two)}"
    )


OLD_TABLES = (
    "sent_deals",
    "alerts",
    "alert_history",
    "category_configs",
    "category_sent_deals",
    "category_stats",
    "feed_deals",
    "source_state",
    "deliveries",
    "digest_runs",
    "notices",
)


async def _apply_v6(path: Path) -> None:
    conn = await aiosqlite.connect(str(path))
    try:
        await migrate(conn, str(path), MIGRATIONS[:6])
        await conn.commit()
    finally:
        await conn.close()


async def _apply_latest(path: Path) -> None:
    conn = await aiosqlite.connect(str(path))
    try:
        await migrate(conn, str(path))
        await conn.commit()
    finally:
        await conn.close()


def _rows(path: Path, table: str) -> list[tuple[Any, ...]]:
    conn = sqlite3.connect(path)
    try:
        rows = conn.execute(f"SELECT * FROM {table}").fetchall()  # noqa: S608
    finally:
        conn.close()
    return sorted(rows, key=repr)


def test_migration_keeps_rows_and_covered_time_bounds_the_group(sim: Sim) -> None:
    path = sim.tmp_path / "v6.db"
    asyncio.run(_apply_v6(path))
    conn = sqlite3.connect(path)
    try:
        conn.executescript(
            """
            INSERT INTO sent_deals (deal_id) VALUES ('deal-1');
            INSERT INTO alerts (id, user_id, query) VALUES (1, 42, 'laptop');
            INSERT INTO alert_history (alert_id, deal_id) VALUES (1, 'deal-1');
            INSERT INTO category_configs
                (id, guild_id, slug, channel_id, schedule_type, schedule_time)
                VALUES (1, 7, 'gry', 1001, 'daily', '09:00');
            INSERT INTO category_sent_deals (category_id, deal_id)
                VALUES (1, 'deal-2');
            INSERT INTO category_stats (category_id, date, deals_found, deals_sent)
                VALUES (1, '2027-01-01', 5, 2);
            INSERT INTO feed_deals
                (thread_id, title, link, posted_at, description, seen_at)
                VALUES (1400001, 'x', 'https://www.pepper.pl/promocje/x-1400001',
                        100.0, 'd', 100.0);
            INSERT INTO source_state
                (source, state, since, failures, last_attempt, last_read)
                VALUES ('feed', 'ok', 100.0, 0, 100.0, 100.0);
            INSERT INTO deliveries (recipient, thread_id, state)
                VALUES ('flights', 1400001, 'sent');
            INSERT INTO digest_runs (digest, schedule, next_run)
                VALUES ('category:1', 'daily 09:00', 200.0);
            INSERT INTO notices (source, since, told)
                VALUES ('pages', 100.0, 'blocked'), ('feed', 100.0, 'blocked');
            """
        )
        conn.commit()
    finally:
        conn.close()
    before = {table: _rows(path, table) for table in OLD_TABLES}
    asyncio.run(_apply_latest(path))
    after = {table: _rows(path, table) for table in OLD_TABLES}
    for table in OLD_TABLES:
        if table == "notices":
            continue
        assert after[table] == before[table], f"rows of {table} changed"
    expected_notices = sorted(
        (row for row in before["notices"] if row[0] != "pages"), key=repr
    )
    assert after["notices"] == expected_notices, (
        f"notices after migration: {after['notices']}, expected {expected_notices}"
    )
    conn = sqlite3.connect(path)
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        feeds = conn.execute("SELECT COUNT(*) FROM group_feeds").fetchone()[0]
        deals = conn.execute("SELECT COUNT(*) FROM group_deals").fetchone()[0]
    finally:
        conn.close()
    assert version == 7, f"user_version was {version}"
    assert {"group_feeds", "group_deals"} <= tables, f"tables: {sorted(tables)}"
    assert (feeds, deals) == (0, 0), f"new tables held rows: {feeds}, {deals}"

    today = "2027-01-14"
    db = sim.db_path
    asyncio.run(_apply_v6(db))
    conn = sqlite3.connect(db)
    try:
        conn.execute(
            "INSERT INTO category_configs"
            " (id, guild_id, slug, channel_id, schedule_type, schedule_time, status,"
            "  min_temperature) VALUES (1, 7, ?, 1001, 'daily', '09:00', 'active', 0)",
            (SLUG,),
        )
        conn.execute(
            "INSERT INTO digest_runs (digest, schedule, next_run, progress, covered)"
            " VALUES ('category:1', 'daily 09:00', ?, NULL, ?)",
            (
                local(f"{today} 09:00").timestamp(),
                local("2027-01-13 09:00").timestamp(),
            ),
        )
        conn.execute(
            "INSERT INTO notices (source, since, told) VALUES ('pages', 100.0, 'blocked')"
        )
        conn.commit()
    finally:
        conn.close()
    old_deal = group_deal(1670001, "Trzy dni temu", published="2027-01-11 10:00")
    sim.site.add(old_deal)
    boot(sim, f"{today} 08:40")
    assert sim.sql("SELECT source FROM notices") == [], "the pages notice was kept"
    assert sim.sql(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
        " AND name IN ('group_feeds', 'group_deals') ORDER BY name"
    ) == [("group_deals",), ("group_feeds",)]
    covered = sim.sql("SELECT covered FROM digest_runs WHERE digest = 'category:1'")
    assert covered == [(local("2027-01-13 09:00").timestamp(),)], (
        f"covered time after migration: {covered}"
    )
    sim.run_until(f"{today} 09:10")
    assert counts(sim, old_deal) == [0], (
        f"a deal posted three days ago was delivered: {counts(sim, old_deal)}"
    )
    stored = sim.sql(
        "SELECT 1 FROM group_deals WHERE slug = ? AND thread_id = ?",
        SLUG, old_deal.id,
    )
    assert stored == [(1,)], "the group feed was not read and stored"


def test_restart_keeps_group_deals_and_skips_fresh_reads(sim: Sim) -> None:
    boot(sim)
    sim.site.add(placeholder(1680000))
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    first = group_deal(1680001, "Pierwszy", published=f"{DAY} 08:45")
    sim.site.add(first)
    sim.run_until(f"{DAY} 09:10")
    assert counts(sim, first) == [1], f"first digest deliveries: {counts(sim, first)}"
    later = group_deal(1680002, "Późniejszy", published=f"{DAY} 09:30")
    sim.site.add(later)
    sim.run_until(f"{DAY} 10:00")
    mark = len(sim.site.requests)
    sim.boot(f"{DAY} 10:01")
    sim.run_until(f"{DAY} 11:50")
    early = [
        request for request in sim.site.requests[mark:]
        if request.path_qs == f"/rss/grupa/{SLUG}"
    ]
    assert not early, (
        f"the group was read less than three hours after its last read: "
        f"{[request.at.strftime('%H:%M:%S') for request in early]}"
    )
    sim.run_until(f"{NEXT_DAY} 09:10")
    got = counts(sim, first, later)
    assert got == [1, 1], f"deliveries after the restart: {got}"


def test_ten_days_off_lose_no_group_deal(sim: Sim) -> None:
    boot(sim, f"{DAY} 08:00")
    sim.site.add(placeholder(1680000))
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    sim.run_until(f"{DAY} 09:20")
    sim.kill()
    target = group_deal(1680001, "Monitor Dell", published=f"{DAY} 10:00")
    sim.site.add(target)
    sim.boot("2027-01-22 12:00")
    sim.run_for(minutes=30)
    assert counts(sim, target) == [1], "the first digest after the break"
    sim.skip_to("2027-01-23 08:50")
    sim.run_until("2027-01-23 09:20")
    assert counts(sim, target) == [1], "the second digest after the break"


def test_upgrade_forgets_the_covered_time_only_without_words(tmp_path: Path) -> None:
    path = tmp_path / "v6.db"
    asyncio.run(_apply_v6(path))
    conn = sqlite3.connect(path)
    try:
        conn.executescript(
            f"""
            INSERT INTO category_configs
                (id, guild_id, slug, channel_id, schedule_type, schedule_time, words)
                VALUES (1, 7, 'gry', 1001, 'daily', '09:00', NULL),
                       (2, 7, 'lampy', 1001, 'daily', '09:00', 'lampa'),
                       (3, 7, '{SLUG}', 1001, 'daily', '09:00', NULL);
            INSERT INTO digest_runs (digest, schedule, next_run, covered)
                VALUES ('category:1', 'daily 09:00', 200.0, 100.0),
                       ('category:2', 'daily 09:00', 200.0, 100.0),
                       ('category:3', 'daily 09:00', 200.0, 100.0),
                       ('flights', 'daily 08:00', 200.0, 100.0);
            """  # noqa: S608
        )
        conn.commit()
    finally:
        conn.close()
    asyncio.run(_apply_latest(path))
    covered = {row[0]: row[4] for row in _rows(path, "digest_runs")}
    assert covered == {
        "category:1": None, "category:2": 100.0, "category:3": 100.0, "flights": 100.0,
    }


TRUNCATED_FEED = '<?xml version="1.0"?><rss><channel><item></rss>'


def test_resuming_during_a_refusal_keeps_an_old_group_deal(sim: Sim) -> None:
    boot(sim)
    sim.site.add(placeholder(1790000))
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    deal = group_deal(1790001, "Monitor Dell", published=f"{DAY} 08:45")
    sim.site.add(deal)
    sim.run_until(f"{DAY} 08:50")
    sim.site.fail(403, "/rss/grupa")
    sim.run_until(f"{DAY} 09:10")
    sim.skip_to("2027-01-16 08:50")
    sim.run_until("2027-01-16 09:10")
    sim.say(2, f"p cat pause:{SLUG}", admin=True)
    sim.run_for(minutes=5)
    sim.say(2, f"p cat resume:{SLUG}", admin=True)
    sim.run_until("2027-01-17 08:50")
    sim.site.heal()
    sim.run_until("2027-01-17 12:00")
    assert counts(sim, deal) == [1], f"deliveries on day 6: {counts(sim, deal)}"
    sim.run_until("2027-01-18 09:10")
    assert counts(sim, deal) == [1], f"deliveries after day 6: {counts(sim, deal)}"


@pytest.mark.parametrize("fault", ["truncated", "404"], ids=["truncated", "not-found"])
def test_weekly_digest_gets_the_deal_after_a_short_group_failure(
    sim: Sim, fault: str
) -> None:
    boot(sim, f"{DAY} 08:00")
    sim.site.add(placeholder(1800000))
    add_schedule(sim, f"{SLUG} weekly 09:00 <#{CHANNEL}> tuesday")
    deal = group_deal(1800001, "Monitor Dell", published=f"{DAY} 08:30")
    sim.site.add(deal)
    sim.run_until(f"{DAY} 08:58")
    if fault == "truncated":
        sim.site.replace(TRUNCATED_FEED, "/rss/grupa")
    else:
        sim.site.fail(404, "/rss/grupa")
    sim.run_until(f"{DAY} 09:05")
    sim.site.heal()
    sim.run_until(f"{DAY} 12:00")
    got = sim.discord.delivered(deal, channel=CHANNEL)
    assert len(got) == 1, f"deal {deal.id} delivered {len(got)} times"
    assert got[0].at <= local(f"{DAY} 10:30"), f"the deal arrived at {got[0].at}"
    told = [
        message for message in sim.discord.sent(channel=CHANNEL)
        if "nothing to show" in message.text
    ]
    assert len(told) <= 1, f"the channel was told {len(told)} times: {[m.text for m in told]}"


def test_words_given_during_a_refusal_use_the_open_run(sim: Sim) -> None:
    boot(sim)
    sim.site.add(placeholder(1810000))
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    deal = Deal(
        1810001, "Zasilacz 750W", published=f"{DAY} 08:40", groups=(),
        category="Elektronika",
    )
    sim.site.add(deal)
    sim.run_until(f"{DAY} 08:50")
    sim.site.fail(403, "/rss/grupa")
    sim.run_until(f"{DAY} 09:10")
    sim.skip_to("2027-01-15 09:50")
    sim.run_until("2027-01-15 10:00")
    sim.say(2, f"p cat words:{SLUG} zasilacz", admin=True)
    sim.run_until("2027-01-15 10:10")
    assert counts(sim, deal) == [1], f"deliveries before the block ended: {counts(sim, deal)}"
    sim.run_until("2027-01-15 10:55")
    sim.site.heal()
    sim.run_until("2027-01-15 12:00")
    assert counts(sim, deal) == [1], f"deliveries after the block ended: {counts(sim, deal)}"


def test_three_refused_groups_leave_the_healthy_one_its_turns(sim: Sim) -> None:
    boot(sim, f"{DAY} 08:00")
    refused = ("aaa", "bbb", "ccc")
    for index, slug in enumerate((*refused, OTHER)):
        sim.site.add(placeholder(1820000 + index, slug))
        add_schedule(sim, f"{slug} daily 09:00 <#{CHANNEL}>")
    sim.run_until(f"{DAY} 09:20")
    for slug in refused:
        sim.site.fail(403, f"/rss/grupa/{slug}")
    start = local(f"{DAY} 10:00")
    deals = [
        group_deal(
            1820100 + hour,
            f"Gra {hour}",
            published=(start + datetime.timedelta(hours=hour)).strftime("%Y-%m-%d %H:%M"),
            slug=OTHER,
        )
        for hour in range(90)
    ]
    sim.site.add(*deals)
    sim.run_until("2027-01-17 12:00")
    got = counts(sim, *deals)
    assert got == [1] * 90, f"deals delivered: {got}"
    reads = [
        request for request in sim.site.requests
        if request.path_qs == f"/rss/grupa/{OTHER}" and request.at >= local(f"{DAY} 09:20")
    ]
    longest = max(shifts(reads))
    assert longest <= datetime.timedelta(hours=8), f"the longest time without a read: {longest}"
