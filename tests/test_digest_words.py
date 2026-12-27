from __future__ import annotations

import asyncio
import datetime
import json
import logging
import re
from typing import Any

import discord
import pytest
from discord.ext import commands
from support.clock import WARSAW, local, real_connect
from support.pepper import Deal, group_page
from support.sim import Sim, require
from support.steps import (
    add_schedule,
    newcomers,
    says_blocked_since,
    says_unreadable_since,
    words_option,
)

SLUG = "podzespoly-komputerowe"
MONITORS = "monitory"
CHANNEL = 1001
DAY = "2027-01-12"
NEXT_DAY = "2027-01-13"
MINUTE = datetime.timedelta(minutes=1)
OLD_ID = 1400000
WORDS = words_option("zasilacz")
NEW_LAYOUT = group_page().replace("ThreadMainListItemNormalizer", "ThreadCardNext")


def boot(sim: Sim, when: str = f"{DAY} 08:00", slug: str = SLUG) -> Deal:
    """Boots with one old deal on the group page; it matches no words."""
    sim.env["FLIGHT_CHANNEL_ID"] = "1002"
    sim.boot(when)
    published = (local(when) - datetime.timedelta(days=10)).strftime("%Y-%m-%d %H:%M")
    old = Deal(OLD_ID, "Stary fotel", published=published, groups=(slug,), category="Dom")
    sim.site.add(old)
    return old


def feed_deal(number: int, published: str = f"{DAY} 08:10", **more: Any) -> Deal:
    more.setdefault("groups", ())
    return Deal(
        OLD_ID + number, f"Zasilacz {number}", published=published, category="Elektronika", **more
    )


def page_deal(number: int, published: str = f"{DAY} 08:10") -> Deal:
    return Deal(
        OLD_ID + number, f"Monitor {number}", published=published, groups=(SLUG,),
        feed_from="2028-01-01 00:00",
    )


def digest_times(sim: Sim) -> list[str]:
    return [
        message.at.astimezone(WARSAW).strftime("%Y-%m-%d %H:%M")
        for message in sim.discord.sent(channel=CHANNEL)
    ]


def counts(sim: Sim, *deals: Deal) -> list[int]:
    return [len(sim.discord.delivered(deal, channel=CHANNEL)) for deal in deals]


def page_requests(sim: Sim, since: str, slug: str = SLUG) -> list[datetime.datetime]:
    return [
        request.at
        for request in sim.site.requests
        if request.path_qs == f"/grupa/{slug}" and request.at >= local(since)
    ]


def group_requests(sim: Sim, since: str) -> list[datetime.datetime]:
    return [
        request.at
        for request in sim.site.requests
        if request.path_qs.startswith("/grupa/") and request.at >= local(since)
    ]


def log_lines(sim: Sim, part: str) -> list[str]:
    return [r.getMessage() for r in sim.logged(logging.INFO) if part in r.getMessage()]


def next_run(sim: Sim) -> str:
    [(stamp,)] = sim.sql("SELECT next_run FROM digest_runs WHERE digest = 'category:1'")
    return datetime.datetime.fromtimestamp(stamp, tz=WARSAW).strftime("%Y-%m-%d %H:%M")


def on_time(sim: Sim, day: str) -> None:
    [at] = [
        message.at
        for message in sim.discord.sent(channel=CHANNEL)
        if message.at.astimezone(WARSAW).strftime("%Y-%m-%d") == day
    ]
    assert local(f"{day} 09:00") <= at <= local(f"{day} 09:05"), f"the digest left at {at}"


def offline_sql(sim: Sim, statement: str) -> None:
    require(not sim.alive, "the bot still uses the database")
    conn = real_connect(str(sim.db_path))
    try:
        conn.execute(statement)
        conn.commit()
    finally:
        conn.close()


def replies(sim: Sim, text: str) -> str:
    mark = len(sim.discord.messages)
    sim.say(2, text, admin=True)
    return "\n".join(m.text for m in sim.discord.messages[mark:] if m.kind == "reply")


def slash(sim: Sim, command: str, **options: Any) -> str:
    mark = len(sim.discord.messages)
    require(sim.slash(2, command, admin=True, **options), f"/{command} was not allowed")
    return "\n".join(m.text for m in sim.discord.messages[mark:] if m.kind == "interaction")


# Runs


@pytest.mark.parametrize("restart", [False, True], ids=["running", "restart"])
def test_page_down_at_nine_sends_the_feed_part_first(sim: Sim, restart: bool) -> None:
    old = boot(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}> {WORDS}")
    feed, page = feed_deal(1), page_deal(2)
    sim.site.add(feed, page)
    sim.run_until(f"{DAY} 08:50")
    sim.site.fail(503, "/grupa")
    sim.run_until(f"{DAY} 09:06")
    on_time(sim, DAY)
    assert counts(sim, feed, page) == [1, 0]
    [first] = sim.discord.sent(channel=CHANNEL)
    assert f"Group pages down since {DAY} 09:0" in first.text, f"no note in {first.text!r}"
    if restart:
        sim.boot(f"{DAY} 09:07")
        sim.run_until(f"{DAY} 09:14")
        early = page_requests(sim, f"{DAY} 09:06")
        assert not early, f"the broken page was asked again at {early}"
    sim.run_until(f"{DAY} 11:00")
    asked = page_requests(sim, f"{DAY} 09:00")
    gaps = [later - earlier for earlier, later in zip(asked, asked[1:], strict=False)]
    assert len(asked) >= 7, f"the page was asked only at {asked}"
    assert min(gaps) >= 14 * MINUTE, f"gaps between the requests were {gaps}"
    sim.site.heal()
    sim.run_until(f"{DAY} 11:20")
    assert counts(sim, old, feed, page) == [1, 1, 1]
    messages = sim.discord.sent(channel=CHANNEL)
    assert len(messages) == 2, f"messages left at {digest_times(sim)}"
    assert "Group pages" not in messages[1].text, f"a note after the outage: {messages[1].text!r}"
    later = feed_deal(3, f"{NEXT_DAY} 08:10")
    sim.site.add(later)
    sim.run_until(f"{NEXT_DAY} 09:20")
    on_time(sim, NEXT_DAY)
    assert counts(sim, old, feed, page, later) == [1, 1, 1, 1]


def test_old_page_deal_waits_until_the_page_answers(sim: Sim) -> None:
    old = boot(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}> {WORDS}")
    sim.discord.fail("send", 403, 50013, "Missing Permissions", channel=CHANNEL)
    sim.run_until(f"{DAY} 09:05")
    require("send" in sim.discord.fault_hits, "the planned send fault was never hit")
    sim.site.fail(503, "/grupa")
    sim.skip_to(f"{NEXT_DAY} 08:50")
    sim.run_until(f"{NEXT_DAY} 08:55")
    sim.discord.heal()
    sim.run_until(f"{NEXT_DAY} 09:40")
    assert counts(sim, old) == [0], f"an old deal was sent without the page: {digest_times(sim)}"
    [(progress,)] = sim.sql("SELECT progress FROM digest_runs WHERE digest = 'category:1'")
    assert "1 deals waiting: older deals wait for the group page" in json.loads(progress)["reason"]
    sim.site.heal()
    sim.run_until(f"{NEXT_DAY} 10:00")
    assert counts(sim, old) == [1], f"after the outage: {log_lines(sim, str(OLD_ID))}"


def test_ten_refused_days_leave_the_last_seven(sim: Sim) -> None:
    old = boot(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}> {WORDS}")
    deals = [feed_deal(day - 11, f"2027-01-{day} 08:10") for day in range(12, 22)]
    sim.site.add(*deals)
    sim.discord.fail("send", 403, 50013, "Missing Permissions", channel=CHANNEL)
    for day in range(12, 22):
        if day > 12:
            sim.skip_to(f"2027-01-{day} 08:50")
        sim.run_until(f"2027-01-{day} 09:05")
    require("send" in sim.discord.fault_hits, "the planned send fault was never hit")
    require(not digest_times(sim), "a refused digest was sent")
    sim.discord.heal()
    sim.run_until("2027-01-21 09:25")
    # the last run is of 01-21 09:00, seven days before it is 01-14 09:00
    assert counts(sim, *deals) == [0] * 3 + [1] * 7
    assert counts(sim, old) == [1], "the page still lists this deal"
    expired = [len(log_lines(sim, f"deal {deal.id} expired for category:1")) for deal in deals]
    assert expired == [1] * 3 + [0] * 7
    rows = sim.sql("SELECT status FROM category_configs")
    assert rows == [("active",)], f"the outage left the digest {rows}"


def test_weekly_digest_one_day_late_loses_nothing(sim: Sim) -> None:
    old = boot(sim, f"{DAY} 09:30")
    add_schedule(sim, f"{SLUG} weekly 09:00 <#{CHANNEL}> tuesday {WORDS}")
    deals = [
        feed_deal(1, f"{DAY} 09:40"),
        page_deal(2, f"{DAY} 10:00"),
        feed_deal(3, "2027-01-15 12:00"),
        feed_deal(4, "2027-01-19 08:10"),
    ]
    sim.site.add(*deals)
    sim.discord.fail("send", 403, 50013, "Missing Permissions", channel=CHANNEL)
    sim.skip_to("2027-01-19 08:50")
    sim.run_until("2027-01-19 09:20")
    require("send" in sim.discord.fault_hits, "the planned send fault was never hit")
    sim.skip_to("2027-01-20 09:00")
    sim.discord.heal()
    sim.run_until("2027-01-20 09:30")
    assert counts(sim, old, *deals) == [1] * 5, f"expired: {log_lines(sim, 'expired')}"
    assert next_run(sim) == "2027-01-26 09:00"


def test_monthly_digest_reaches_back_over_the_month(sim: Sim) -> None:
    boot(sim)
    add_schedule(sim, f"{SLUG} monthly 09:00 <#{CHANNEL}> 12 {WORDS}")
    sim.run_until(f"{DAY} 09:10")
    target = feed_deal(1, "2027-01-23 10:00")
    sim.skip_to("2027-01-23 10:10")
    sim.site.add(target)
    sim.run_until("2027-01-23 10:40")
    sim.site.add(*newcomers(30, "2027-01-23 11:00"))
    sim.skip_to("2027-02-12 08:50")
    sim.run_until("2027-02-12 09:10")
    assert counts(sim, target) == [1], f"digests left at {digest_times(sim)}"


def test_new_digest_does_not_empty_the_whole_feed(sim: Sim) -> None:
    boot(sim)
    earlier, fresh = feed_deal(1), feed_deal(2, "2027-01-15 08:10")
    sim.site.add(earlier, fresh)
    sim.run_until(f"{DAY} 08:20")
    sim.skip_to("2027-01-15 08:30")
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}> {WORDS}")
    kept = sim.sql("SELECT 1 FROM feed_deals WHERE thread_id = ?", earlier.id)
    require(kept, "the feed did not keep the earlier deal")
    sim.run_until("2027-01-15 09:10")
    assert counts(sim, earlier, fresh) == [0, 1]


@pytest.mark.parametrize("fault", ["blocked", "unreadable"])
def test_digest_without_words_says_once_that_the_pages_are_blocked(sim: Sim, fault: str) -> None:
    boot(sim, slug=MONITORS)
    add_schedule(sim, f"{MONITORS} daily 09:00 <#{CHANNEL}>")
    sim.run_until(f"{DAY} 08:50")
    if fault == "blocked":
        sim.site.fail(403, "/grupa")
    else:
        sim.site.replace(NEW_LAYOUT, "/grupa")
    sim.run_until(f"{DAY} 09:20")
    # the flight digest may have asked for its page first
    first = next(
        request.at
        for request in sim.site.requests
        if request.path_qs.startswith("/grupa/") and request.at >= local(f"{DAY} 08:50")
    )
    [message] = sim.discord.sent(channel=CHANNEL)
    says = says_blocked_since if fault == "blocked" else says_unreadable_since
    assert says(message.text, first), f"the message says {message.text!r}"
    assert "nothing to show" in message.text
    sim.boot(f"{DAY} 09:21")
    sim.run_until(f"{DAY} 12:00")
    assert len(digest_times(sim)) == 1, f"messages left at {digest_times(sim)}"
    sim.skip_to(f"{NEXT_DAY} 08:50")
    sim.run_until(f"{NEXT_DAY} 10:00")
    assert len(digest_times(sim)) == 2, f"messages left at {digest_times(sim)}"
    assert next_run(sim) == "2027-01-14 09:00"


def fail_sends(sim: Sim, failure: Exception, *, times: int = 100) -> list[datetime.datetime]:
    """The first sends fail for the bot; all but the rate limited ones arrive."""
    original = sim.discord.dispatch
    failed: list[datetime.datetime] = []

    async def dispatch(method: str, url: Any, body: Any) -> tuple[int, Any]:
        sends = method == "POST" and url.path.endswith(f"/{CHANNEL}/messages")
        if sends and isinstance(failure, discord.RateLimited) and len(failed) < times:
            failed.append(sim.now)
            raise failure
        answer: tuple[int, Any] = await original(method, url, body)
        if sends and len(failed) < times:
            failed.append(sim.now)
            raise failure
        return answer

    sim.monkeypatch.setattr(sim.discord, "dispatch", dispatch)
    return failed


@pytest.mark.parametrize("fault", ["forbidden", "rate_limit", "channel_not_read"])
def test_refused_announcement_comes_later_once(sim: Sim, fault: str) -> None:
    boot(sim, slug=MONITORS)
    add_schedule(sim, f"{MONITORS} daily 09:00 <#{CHANNEL}>")
    sim.site.fail(403, "/grupa")
    if fault == "channel_not_read":
        sim.kill()
        sim.discord.guild_available = False
        sim.discord.fail("fetch_channel", 500)
        sim.boot(f"{DAY} 08:50")
        reason = "HTTP 500"
    elif fault == "rate_limit":
        fail_sends(sim, discord.RateLimited(1800), times=1)
        reason = "RateLimited"
    else:
        sim.discord.fail("send", 403, 50013, "Missing Permissions", channel=CHANNEL)
        reason = "HTTP 403"
    sim.run_until(f"{DAY} 09:10")
    [(progress,)] = sim.sql("SELECT progress FROM digest_runs WHERE digest = 'category:1'")
    assert json.loads(progress)["reason"].startswith(f"announcement failed: {reason}")
    assert json.loads(progress)["announced"] is False
    sim.discord.heal()
    sim.run_until(f"{DAY} 12:00")
    [message] = sim.discord.sent(channel=CHANNEL)
    assert local(f"{DAY} 09:14") <= message.at <= local(f"{DAY} 09:17"), f"sent {message.at}"
    assert next_run(sim) == f"{NEXT_DAY} 09:00"


@pytest.mark.parametrize("fault", ["server_error", "timeout"])
def test_uncertain_announcement_is_not_repeated(sim: Sim, fault: str) -> None:
    boot(sim, slug=MONITORS)
    add_schedule(sim, f"{MONITORS} daily 09:00 <#{CHANNEL}>")
    sim.site.fail(403, "/grupa")
    if fault == "server_error":
        sim.discord.fail("send", 500, channel=CHANNEL)
    else:
        fail_sends(sim, asyncio.TimeoutError(), times=3)
    sim.run_until(f"{DAY} 09:10")
    sim.discord.heal()
    sim.run_until(f"{DAY} 12:00")
    assert len(digest_times(sim)) == int(fault == "timeout"), f"sent at {digest_times(sim)}"
    assert len(log_lines(sim, "the announcement may have arrived")) == 1
    assert next_run(sim) == f"{NEXT_DAY} 09:00"


def test_crash_after_the_announcement_does_not_repeat_it(sim: Sim) -> None:
    boot(sim, slug=MONITORS)
    add_schedule(sim, f"{MONITORS} daily 09:00 <#{CHANNEL}>")
    sim.site.fail(403, "/grupa")
    sim.discord.crash_on_send(accepted=True)
    sim.run_until(f"{DAY} 09:10")
    require(not sim.alive, "the planned crash did not happen")
    sim.boot(f"{DAY} 09:12")
    sim.run_until(f"{DAY} 12:00")
    assert len(digest_times(sim)) == 1, f"messages left at {digest_times(sim)}"
    assert next_run(sim) == f"{NEXT_DAY} 09:00"


def test_crash_after_a_digest_is_not_followed_by_nothing_to_show(sim: Sim) -> None:
    boot(sim, slug=MONITORS)
    add_schedule(sim, f"{MONITORS} daily 09:00 <#{CHANNEL}>")
    target = feed_deal(1, groups=(MONITORS,))
    sim.site.add(target)
    refuse_first_day(sim)
    sim.site.fail(403, "/grupa")
    original = sim.bot.db.update_category_last_run

    async def crash(category_id: int) -> None:
        if sim.discord.sent(channel=CHANNEL):
            sim.crash()
            await asyncio.get_running_loop().create_future()
        await original(category_id)

    sim.monkeypatch.setattr(sim.bot.db, "update_category_last_run", crash)
    sim.run_until(f"{NEXT_DAY} 09:10")
    require(not sim.alive, "the planned crash did not happen")
    sim.boot(f"{NEXT_DAY} 09:12")
    sim.run_until(f"{NEXT_DAY} 10:00")
    [message] = sim.discord.sent(channel=CHANNEL)
    assert message.shows(target), f"the digest says {message.text!r}"
    assert next_run(sim) == "2027-01-14 09:00"


@pytest.mark.parametrize("fault", ["blocked", "unreadable"])
def test_open_run_without_words_reads_the_page_again(sim: Sim, fault: str) -> None:
    old = boot(sim, slug=MONITORS)
    add_schedule(sim, f"{MONITORS} weekly 09:00 <#{CHANNEL}> tuesday")
    if fault == "blocked":
        sim.site.fail(403, "/grupa")
    else:
        sim.site.replace(NEW_LAYOUT, "/grupa")
    sim.discord.fail("send", 403, 50013, "Missing Permissions", channel=CHANNEL)
    sim.run_until(f"{DAY} 11:30")
    asked = page_requests(sim, f"{DAY} 09:00", MONITORS)
    if fault == "blocked":
        # the flight digest shares the pause between two requests
        asked = group_requests(sim, f"{DAY} 09:00")
    gaps = [later - earlier for earlier, later in zip(asked, asked[1:], strict=False)]
    least = 60 if fault == "blocked" else 14
    assert len(asked) >= 2, f"the page was asked only at {asked}"
    assert min(gaps) >= least * MINUTE, f"gaps between the requests were {gaps}"
    sim.site.heal()
    sim.skip_to("2027-01-14 12:00")
    sim.discord.heal()
    sim.run_until("2027-01-14 13:00")
    [message] = sim.discord.sent(channel=CHANNEL)
    assert message.shows(old), f"the digest says {message.text!r}"
    assert "Group pages" not in message.text
    assert next_run(sim) == "2027-01-19 09:00"


def test_page_down_without_words_announces_nothing(sim: Sim) -> None:
    old = boot(sim, slug=MONITORS)
    add_schedule(sim, f"{MONITORS} daily 09:00 <#{CHANNEL}>")
    sim.site.fail(503, "/grupa")
    sim.run_until(f"{DAY} 10:00")
    assert digest_times(sim) == []
    sim.site.heal()
    sim.run_until(f"{DAY} 10:20")
    assert counts(sim, old) == [1]


def test_deal_expired_on_the_page_is_not_taken_from_the_feed(sim: Sim) -> None:
    boot(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}> {WORDS}")
    expired, control = feed_deal(1, groups=(SLUG,), expired=True), feed_deal(2, groups=(SLUG,))
    sim.site.add(expired, control)
    sim.run_until(f"{DAY} 09:10")
    kept = sim.sql("SELECT 1 FROM feed_deals WHERE thread_id = ?", expired.id)
    require(kept, "the feed did not show the expired deal")
    assert counts(sim, expired, control) == [0, 1]
    assert log_lines(sim, "not in") == [f"deal {expired.id} not in category:1: expired"]


def morning(sim: Sim, day: str) -> None:
    sim.skip_to(f"{day} 08:50")
    sim.run_until(f"{day} 09:20")


def refuse_first_day(sim: Sim) -> None:
    sim.discord.fail("send", 403, 50013, "Missing Permissions", channel=CHANNEL)
    sim.run_until(f"{DAY} 09:05")
    require("send" in sim.discord.fault_hits, "the planned send fault was never hit")
    # healed only before the next run, or a retry would send the deal today
    sim.skip_to(f"{NEXT_DAY} 08:50")
    sim.discord.heal()


def test_expired_delivery_comes_back_with_the_page(sim: Sim) -> None:
    old = boot(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}> {WORDS}")
    refuse_first_day(sim)
    sim.site.fail(403, "/grupa")
    sim.run_until(f"{NEXT_DAY} 09:20")
    assert len(log_lines(sim, f"deal {old.id} expired for category:1")) == 1
    assert counts(sim, old) == [0]
    sim.site.heal()
    for day in ("2027-01-14", "2027-01-15"):
        morning(sim, day)
        assert counts(sim, old) == [1], f"on {day}: digests left at {digest_times(sim)}"


def test_deal_expired_on_the_page_stays_away_after_it_left(sim: Sim) -> None:
    boot(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}> {WORDS}")
    expired = feed_deal(1, groups=(SLUG,), expired=True)
    control = feed_deal(2, f"{NEXT_DAY} 08:10")
    sim.site.add(expired, control)
    sim.run_until(f"{DAY} 09:20")
    expired.groups = ()
    morning(sim, NEXT_DAY)
    require(
        sim.sql("SELECT 1 FROM feed_deals WHERE thread_id = ?", expired.id),
        "the feed did not keep the expired deal",
    )
    assert counts(sim, expired, control) == [0, 1]


def test_waiting_deal_that_expires_on_the_page_is_not_sent(sim: Sim) -> None:
    old = boot(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}> {WORDS}")
    target = page_deal(1)
    sim.site.add(target)
    refuse_first_day(sim)
    target.expired = True
    sim.run_until(f"{NEXT_DAY} 09:20")
    assert counts(sim, old, target) == [1, 0]
    line = f"deal {target.id} dropped for category:1: expired on Pepper"
    assert log_lines(sim, "dropped for") == [line]


def test_deal_active_again_on_the_page_is_sent_once(sim: Sim) -> None:
    boot(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}> {WORDS}")
    target = feed_deal(1, groups=(SLUG,), expired=True)
    sim.site.add(target)
    sim.run_until(f"{DAY} 09:20")
    assert counts(sim, target) == [0]
    target.expired = False
    for day in (NEXT_DAY, "2027-01-14"):
        morning(sim, day)
        assert counts(sim, target) == [1], f"on {day}: digests left at {digest_times(sim)}"


def test_leftover_deals_without_words_do_not_name_the_feed(sim: Sim) -> None:
    boot(sim, slug=MONITORS)
    add_schedule(sim, f"{MONITORS} daily 09:00 <#{CHANNEL}>")
    target = feed_deal(1, groups=(MONITORS,))
    sim.site.add(target)
    refuse_first_day(sim)
    sim.site.fail(403, "/grupa")
    sim.run_until(f"{NEXT_DAY} 09:20")
    [message] = sim.discord.sent(channel=CHANNEL)
    assert message.shows(target), f"the digest shows {message.text!r}"
    assert re.search(
        r"⚠️ Group pages blocked since \S+ \d\d:\d\d: new deals of this group cannot be read\.",
        message.text,
    ), f"the digest says {message.text!r}"
    assert "news feed" not in message.text


def test_leftover_page_deals_name_the_feed_only_for_new_deals(sim: Sim) -> None:
    old = boot(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}> {WORDS}")
    target = page_deal(1)
    sim.site.add(target)
    refuse_first_day(sim)
    old.groups = ()
    sim.site.fail(403, "/grupa")
    sim.run_until(f"{NEXT_DAY} 09:20")
    [message] = sim.discord.sent(channel=CHANNEL)
    assert message.shows(target), f"the digest shows {message.text!r}"
    assert re.search(
        r"⚠️ Group pages blocked since \S+ \d\d:\d\d: "
        r"new deals come from the news feed, without temperature\.",
        message.text,
    ), f"the digest says {message.text!r}"


def test_digest_with_words_and_no_hits_stays_silent_while_blocked(sim: Sim) -> None:
    boot(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}> {WORDS}")
    sim.site.fail(403, "/grupa")
    sim.run_until(f"{DAY} 10:00")
    require(group_requests(sim, f"{DAY} 09:00"), "no page was asked")
    assert digest_times(sim) == []
    assert next_run(sim) == f"{NEXT_DAY} 09:00"


def test_page_that_stays_down_is_logged_when_it_changes(sim: Sim) -> None:
    boot(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}> {WORDS}")
    sim.site.fail(503, "/grupa")
    sim.run_until(f"{DAY} 11:00")
    require(len(page_requests(sim, f"{DAY} 09:00")) >= 7, "the page was not asked again")
    [down] = log_lines(sim, f"Scrape failed for {SLUG}")
    assert "group pages down since" in down
    sim.site.heal()
    sim.site.fail(403, "/grupa")
    sim.run_until(f"{DAY} 11:30")
    [_, blocked] = log_lines(sim, f"Scrape failed for {SLUG}")
    assert "group pages blocked since" in blocked


def test_deal_refused_in_the_feed_and_on_the_page_is_logged_once(sim: Sim) -> None:
    boot(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}> max:50 {WORDS}")
    target = feed_deal(1, groups=(SLUG,), price=150)
    sim.site.add(target)
    sim.run_until(f"{DAY} 08:50")
    sim.site.fail(503, "/grupa")
    sim.run_until(f"{DAY} 09:40")
    sim.site.heal()
    sim.run_until(f"{DAY} 10:00")
    assert next_run(sim) == f"{NEXT_DAY} 09:00", "the page was not read"
    line = f"deal {target.id} not in category:1: price 150 zł is over the cap of 50 zł"
    assert [text for text in log_lines(sim, "not in") if str(target.id) in text] == [line]


def test_refused_deal_is_logged_once(sim: Sim) -> None:
    boot(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}> min:100 {WORDS}")
    target = feed_deal(1)
    sim.site.add(target)
    sim.run_until(f"{DAY} 08:20")
    sim.site.fail(403)
    sim.run_until(f"{DAY} 11:00")
    line = (
        f"deal {target.id} not in category:1: temperature unknown, "
        "the digest wants at least 100°"
    )
    assert log_lines(sim, "not in") == [line]
    sim.run_until(f"{NEXT_DAY} 09:20")
    assert log_lines(sim, "not in") == [line]
    assert counts(sim, target) == [0]


def test_feed_and_pages_blocked_at_nine(sim: Sim) -> None:
    boot(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}> {WORDS}")
    target = feed_deal(1, f"{DAY} 08:50")
    sim.site.add(target)
    sim.run_until(f"{DAY} 08:20")
    sim.site.fail(403)
    sim.run_until(f"{DAY} 10:30")
    require(sim.call(lambda bot: bot.source.status()).feed.state == "blocked", "the feed works")
    assert digest_times(sim) == []
    errors = [r.getMessage() for r in sim.logged(logging.ERROR) if "Scrape failed" in r.message]
    assert len(errors) <= 2, f"one blocked page was logged as {errors}"
    sim.site.heal()
    sim.site.fail(403, "/grupa")
    # the feed is asked again an hour after the first refusal and six after the second
    sim.run_until(f"{DAY} 17:00")
    [message] = sim.discord.sent(channel=CHANNEL)
    assert message.shows(target), f"the digest shows {message.text!r}"
    assert "Group pages blocked since" in message.text
    assert next_run(sim) == f"{NEXT_DAY} 09:00"


def test_page_read_while_the_feed_is_blocked_ends_the_run(sim: Sim) -> None:
    old = boot(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}> {WORDS}")
    sim.site.fail(403, "/rss")
    sim.run_until(f"{DAY} 09:20")
    assert counts(sim, old) == [1]
    assert next_run(sim) == f"{NEXT_DAY} 09:00"
    assert len(page_requests(sim, f"{DAY} 09:00")) == 1


def test_blocked_page_that_is_back_before_the_feed_fills_the_digest(sim: Sim) -> None:
    boot(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}> {WORDS}")
    target = page_deal(1)
    sim.site.add(target)
    sim.run_until(f"{DAY} 08:20")
    sim.site.fail(403)
    sim.run_until(f"{DAY} 09:40")
    sim.site.heal()
    sim.site.fail(403, "/rss")
    sim.run_until(f"{DAY} 10:30")
    require(sim.call(lambda bot: bot.source.status()).feed.state == "blocked", "the feed works")
    assert counts(sim, target) == [1], f"digests left at {digest_times(sim)}"
    assert next_run(sim) == f"{NEXT_DAY} 09:00"


def test_deal_shown_late_by_the_feed_comes_the_next_day(sim: Sim) -> None:
    boot(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}> {WORDS}")
    target = feed_deal(1, f"{DAY} 08:50", feed_from=f"{DAY} 09:10")
    sim.site.add(target)
    sim.run_until(f"{DAY} 08:55")
    sim.site.fail(403, "/grupa")
    sim.run_until(f"{DAY} 11:00")
    assert counts(sim, target) == [0]
    assert next_run(sim) == f"{NEXT_DAY} 09:00", "the run of the first day is still open"
    sim.run_until(f"{NEXT_DAY} 09:10")
    on_time(sim, NEXT_DAY)
    assert counts(sim, target) == [1]


def test_group_without_a_page_is_filled_from_the_feed(sim: Sim) -> None:
    old = boot(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}> {WORDS}")
    target = feed_deal(1)
    sim.site.remove(old)
    sim.site.add(target)
    sim.run_until(f"{DAY} 10:00")
    [message] = sim.discord.sent(channel=CHANNEL)
    assert message.shows(target)
    assert "Group pages" not in message.text
    assert len(page_requests(sim, f"{DAY} 09:00")) == 1


def test_unreadable_page_is_asked_once(sim: Sim) -> None:
    boot(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}> {WORDS}")
    target = feed_deal(1)
    sim.site.add(target)
    sim.site.replace(NEW_LAYOUT, "/grupa")
    sim.run_until(f"{DAY} 10:00")
    asked = page_requests(sim, f"{DAY} 09:00")
    assert len(asked) == 1, f"the page was asked at {asked}"
    [message] = sim.discord.sent(channel=CHANNEL)
    assert message.shows(target)
    assert says_unreadable_since(message.text, asked[0]), f"the digest says {message.text!r}"


def test_late_digest_waits_for_the_first_read_of_the_feed(sim: Sim) -> None:
    boot(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}> {WORDS}")
    late = feed_deal(2, f"{DAY} 09:20")
    sim.site.add(feed_deal(1), late)
    sim.run_until(f"{DAY} 08:48")
    sim.site.fail(403, "/grupa")
    with pytest.raises(Exception, match="group pages blocked"):
        sim.call(lambda bot: bot.source.group(SLUG))
    sim.kill()
    original = sim.site.handle

    async def handle(session: Any, method: str, url: Any, timeout: Any) -> Any:
        if url.path.startswith("/rss"):
            await asyncio.sleep(5)
        return await original(session, method, url, timeout)

    sim.monkeypatch.setattr(sim.site, "handle", handle)
    # the pages are refused without a request, so nothing else holds the digest back
    sim.boot(f"{DAY} 09:25")
    sim.run_until(f"{DAY} 09:40")
    assert counts(sim, late) == [1], f"digests left at {digest_times(sim)}"


def test_digests_start_without_the_alerts(sim: Sim) -> None:
    original = commands.Bot.load_extension

    async def load_extension(bot: Any, name: str, **kwargs: Any) -> None:
        if name == "cogs.alerts":
            raise RuntimeError("no alerts")
        await original(bot, name, **kwargs)

    sim.monkeypatch.setattr(commands.Bot, "load_extension", load_extension)
    old = boot(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}> {WORDS}")
    sim.run_until(f"{DAY} 09:05")
    require(not sim.sql("SELECT 1 FROM feed_deals"), "the feed was read without the alerts")
    assert counts(sim, old) == [1]


def test_damaged_page_time_delays_no_digest(sim: Sim) -> None:
    old = boot(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}> {WORDS}")
    sim.kill()
    nine = local(f"{DAY} 09:00")
    text = json.dumps(
        {
            "planned": nine.timestamp(),
            "page_done": False,
            "page_after": (nine + datetime.timedelta(days=300)).timestamp(),
            "feed_done": False,
            "note": None,
            "sent": 0,
            "reason": None,
        }
    )
    offline_sql(sim, f"UPDATE digest_runs SET progress = '{text}'")  # noqa: S608
    sim.boot(f"{DAY} 08:50")
    sim.run_until(f"{DAY} 09:02")
    assert not log_lines(sim, "unreadable progress")
    assert counts(sim, old) == [1]


def test_unreadable_stored_words_are_logged_once(sim: Sim) -> None:
    boot(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    target = feed_deal(1)
    sim.site.add(target)
    sim.kill()
    offline_sql(sim, "UPDATE category_configs SET words = '-laptop'")
    sim.boot(f"{DAY} 08:50")
    sim.run_until(f"{DAY} 09:20")
    assert len(log_lines(sim, "cannot be read")) == 1
    assert counts(sim, target) == [1], "the starting list was not used"


# Commands


def change_words(sim: Sim, way: str, slug: str, words: str) -> str:
    if way == "text":
        return replies(sim, f"p cat words:{slug} {words}")
    return slash(sim, "category words", slug=slug, words=words)


@pytest.mark.parametrize("way", ["text", "slash"])
def test_words_are_changed_in_place(sim: Sim, way: str) -> None:
    old = boot(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}> {WORDS}")
    first = feed_deal(1)
    lamp = Deal(OLD_ID + 2, "Lampa", published=f"{DAY} 08:10", groups=(), category="Dom")
    red = Deal(OLD_ID + 3, "Lampa czerwona", published=f"{DAY} 08:10", groups=(), category="Dom")
    sim.site.add(first, lamp, red)
    sim.run_until(f"{DAY} 09:20")
    assert counts(sim, old, first, lamp, red) == [1, 1, 0, 0]
    text = change_words(sim, way, SLUG, "zasilacz,lampa, -czerwona")
    assert text == f"✅ Words of **{SLUG}**:\n🔎 zasilacz, lampa, -czerwona"
    assert stored(sim) == [(SLUG, "zasilacz, lampa, -czerwona", 0, None, None)]
    assert len(digest_times(sim)) == 1
    morning(sim, NEXT_DAY)
    assert counts(sim, old, first, lamp, red) == [1, 1, 1, 0]


def test_words_given_while_the_pages_are_blocked_fill_the_digest(sim: Sim) -> None:
    old = boot(sim, slug=MONITORS)
    add_schedule(sim, f"{MONITORS} daily 09:00 <#{CHANNEL}>")
    shown = feed_deal(1, groups=(MONITORS,))
    sim.site.add(shown)
    sim.run_until(f"{DAY} 09:20")
    fresh = feed_deal(2, f"{NEXT_DAY} 08:10")
    sim.site.add(fresh)
    sim.site.fail(403, "/grupa")
    morning(sim, NEXT_DAY)
    advice = sim.discord.sent(channel=CHANNEL)[-1].text
    assert f"`p cat words:{MONITORS} a, b`" in advice, f"the message says {advice!r}"
    replies(sim, f"p cat words:{MONITORS} zasilacz")
    morning(sim, "2027-01-14")
    assert counts(sim, old, shown, fresh) == [1, 1, 1]


@pytest.mark.parametrize("way", ["text", "slash"])
@pytest.mark.parametrize(
    ("slug", "words", "answer"),
    [
        (SLUG, "-laptop", "❌ Words need at least one phrase to look for."),
        (SLUG, "ryzen, !!!", "❌ Each phrase needs at least one letter or digit."),
        ("lampy", "lampa", "⚠️ **lampy** not found."),
    ],
)
def test_refused_change_of_words(sim: Sim, way: str, slug: str, words: str, answer: str) -> None:
    boot(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}> {WORDS}")
    assert change_words(sim, way, slug, words) == answer
    assert stored(sim) == [(SLUG, "zasilacz", 0, None, None)]


def test_change_of_words_without_words_or_rights(sim: Sim) -> None:
    boot(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}> {WORDS}")
    assert replies(sim, "p cat words:") == "❌ `p cat words:slug a, b, -c`"
    text = replies(sim, f"p cat words:{SLUG}")
    assert text == "❌ Words need at least one phrase to look for."
    sim.say(3, f"p cat words:{SLUG} lampa")
    sim.slash(3, "category words", slug=SLUG, words="lampa")
    assert stored(sim) == [(SLUG, "zasilacz", 0, None, None)]


def stored(sim: Sim) -> list[tuple[Any, ...]]:
    return sim.sql("SELECT slug, words, min_temperature, max_price, schedule_day "
                   "FROM category_configs")


@pytest.mark.parametrize(
    "words", ["zasilacz, min:5", "zasilacz, max:9", "min:5, friday", "words:x, <#1002>"]
)
def test_words_may_look_like_options(sim: Sim, words: str) -> None:
    boot(sim)
    text = replies(
        sim, f"p cat add:{SLUG} weekly 09:00 <#{CHANNEL}> tuesday max:50 words:{words}"
    )
    assert stored(sim) == [(SLUG, words, 0, 50.0, "tuesday")]
    assert words in text, f"the bot answered {text!r}"
    assert words in replies(sim, "p cat list")


def test_slash_command_takes_words(sim: Sim) -> None:
    boot(sim)
    text = slash(
        sim, "category add", slug=SLUG, frequency="daily", time="09:00", words="zasilacz,-laptop"
    )
    assert stored(sim) == [(SLUG, "zasilacz, -laptop", 0, None, None)]
    assert "zasilacz, -laptop" in text, f"the bot answered {text!r}"


@pytest.mark.parametrize(
    ("slug", "expected"),
    [(SLUG, "starting list: procesor, ryzen"), (MONITORS, "none: group page only")],
)
def test_confirmation_and_list_name_the_words(sim: Sim, slug: str, expected: str) -> None:
    boot(sim, slug=slug)
    text = replies(sim, f"p cat add:{slug} daily 09:00 <#{CHANNEL}>")
    assert expected in text, f"the bot answered {text!r}"
    assert stored(sim) == [(slug, None, 0, None, None)]
    for shown in (replies(sim, "p cat list"), slash(sim, "category list")):
        [line] = [line for line in shown.splitlines() if expected in line]
        assert len(line) <= 100, f"the line has {len(line)} characters"


@pytest.mark.parametrize(
    ("words", "reason"),
    [
        ("", "Words need at least one phrase to look for."),
        ("-laptop", "Words need at least one phrase to look for."),
        ("ryzen, !!!", "Each phrase needs at least one letter or digit."),
        ("a" * 101, "Each phrase may have at most 100 characters."),
    ],
)
def test_unusable_words_are_refused(sim: Sim, words: str, reason: str) -> None:
    boot(sim)
    text = replies(sim, f"p cat add:{SLUG} daily 09:00 <#{CHANNEL}> words:{words}")
    assert text == f"❌ {reason}"
    text = slash(
        sim, "category add", slug=SLUG, frequency="daily", time="09:00", words=words
    )
    assert text == f"❌ {reason}"
    assert stored(sim) == []


@pytest.mark.parametrize("way", ["text", "slash"])
@pytest.mark.parametrize(
    ("slug", "words", "created"),
    [
        pytest.param(MONITORS, "monitor", True, id="own_words"),
        pytest.param(SLUG, None, True, id="starting_list"),
        pytest.param(MONITORS, None, False, id="no_words"),
    ],
)
def test_adding_while_the_pages_are_blocked(
    sim: Sim, way: str, slug: str, words: str | None, created: bool
) -> None:
    boot(sim, slug=slug)
    sim.site.fail(403, "/grupa")
    if way == "text":
        option = "" if words is None else f" words:{words}"
        text = replies(sim, f"p cat add:{slug} daily 09:00 <#{CHANNEL}>{option}")
    else:
        text = slash(
            sim, "category add", slug=slug, frequency="daily", time="09:00", words=words
        )
    [asked] = page_requests(sim, f"{DAY} 08:00", slug)
    assert says_blocked_since(text, asked), f"the bot answered {text!r}"
    if created:
        assert "the slug could not be checked." in text
        assert stored(sim) == [(slug, words, 0, None, None)]
    else:
        assert "❌" in text
        assert "Add `words:` to create the digest anyway." in text
        assert stored(sim) == []


@pytest.mark.parametrize(
    ("slug", "answer"),
    [("lampy", "not found on Pepper.pl"), ("Bad_Slug", "Invalid slug")],
)
def test_unknown_slug_is_refused_with_words_too(sim: Sim, slug: str, answer: str) -> None:
    boot(sim)
    text = replies(sim, f"p cat add:{slug} daily 09:00 <#{CHANNEL}> {WORDS}")
    assert answer in text, f"the bot answered {text!r}"
    assert stored(sim) == []


def snapshot(sim: Sim) -> list[list[tuple[Any, ...]]]:
    tables = ("deliveries", "digest_runs", "category_configs")
    return [sim.sql(f"SELECT * FROM {table}") for table in tables]  # noqa: S608


@pytest.mark.parametrize("way", ["text", "slash"])
def test_manual_run_shows_feed_deals_while_pages_are_blocked(sim: Sim, way: str) -> None:
    boot(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}> {WORDS}")
    target = feed_deal(1)
    sim.site.add(target)
    sim.site.fail(403, "/grupa")
    sim.run_until(f"{DAY} 08:20")
    before = snapshot(sim)
    if way == "text":
        replies(sim, f"p cat run:{SLUG}")
    else:
        assert "Sent 1 deals" in slash(sim, "category trigger", slug=SLUG)
    [message] = sim.discord.sent(channel=CHANNEL)
    assert message.shows(target)
    assert "Group pages blocked since" in message.text
    assert snapshot(sim) == before


def test_manual_run_never_asks_a_blocked_page(sim: Sim) -> None:
    boot(sim)
    add_schedule(sim, f"{SLUG} weekly 09:00 <#{CHANNEL}> monday {WORDS}")
    target = feed_deal(1)
    sim.site.add(target)
    sim.site.fail(403, "/grupa")
    sim.run_until(f"{DAY} 12:00")
    with pytest.raises(Exception, match="group pages blocked"):
        sim.call(lambda bot: bot.source.group(SLUG, for_digest=True))
    for _ in range(8):
        due = sim.call(lambda bot: bot.source.status()).pages.next_attempt
        if due <= sim.now:
            break
        sim.run_until(due + MINUTE)
    require(due <= sim.now, "the next attempt never came")
    asked = len(page_requests(sim, f"{DAY} 08:00"))
    replies(sim, f"p cat run:{SLUG}")
    assert len(page_requests(sim, f"{DAY} 08:00")) == asked
    [message] = sim.discord.sent(channel=CHANNEL)
    assert message.shows(target)
    assert "Group pages blocked since" in message.text


def test_manual_run_while_the_page_is_down_says_only_that(sim: Sim) -> None:
    boot(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}> {WORDS}")
    sim.site.add(feed_deal(1))
    sim.run_until(f"{DAY} 08:20")
    sim.site.fail(503, "/grupa")
    replies(sim, f"p cat run:{SLUG}")
    [message] = sim.discord.sent(channel=CHANNEL)
    [line] = [line for line in message.text.splitlines() if "Group pages" in line]
    assert re.fullmatch(r"⚠️ Group pages down since \S+ 08:20\.", line), f"it says {line!r}"


@pytest.mark.parametrize("way", ["text", "slash"])
def test_manual_run_without_words_says_why_it_failed(sim: Sim, way: str) -> None:
    boot(sim, slug=MONITORS)
    add_schedule(sim, f"{MONITORS} daily 09:00 <#{CHANNEL}>")
    sim.site.fail(403, "/grupa")
    sim.run_for(minutes=6)
    if way == "text":
        text = replies(sim, f"p cat run:{MONITORS}")
    else:
        text = slash(sim, "category trigger", slug=MONITORS)
    assert re.search(r"❌ Failed to fetch deals\. Group pages blocked since \S+ 08:0\d\.", text), (
        f"the bot answered {text!r}"
    )
    assert digest_times(sim) == []


def test_list_of_twenty_digests_with_long_words_is_accepted(sim: Sim) -> None:
    boot(sim)
    slugs = [f"{'a' * 47}-{number:02}" for number in range(20)]
    words = ", ".join(f"{number:02}{'b' * 90}" for number in range(10))

    async def fill(bot: Any) -> None:
        for slug in slugs:
            await bot.db.add_category_config(
                guild_id=800, slug=slug, channel_id=2**63 - 1, schedule_type="biweekly",
                schedule_time="09:00", schedule_day="wednesday", min_temperature=100000,
                max_price=123456.78, words=words,
            )

    sim.call(fill)
    mark = len(sim.discord.refused)
    for shown in (replies(sim, "p cat list"), slash(sim, "category list")):
        assert [slug for slug in slugs if slug not in shown] == []
        assert shown.count("🔎 00b") == 20
    assert not sim.discord.refused[mark:]
