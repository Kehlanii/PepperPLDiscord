from __future__ import annotations

import datetime
import logging
from typing import Any

import pytest
from support.clock import WARSAW, real_connect
from support.pepper import Deal
from support.sim import Sim, require
from support.steps import add_schedule, newcomers, words_option

SLUG = "podzespoly-komputerowe"
MONITORS = "monitory"
FLIGHTS = "bilety-lotnicze"
CHANNEL = 1001
DAY = "2027-01-12"  # a Tuesday
WORDS = words_option("zasilacz")


def boot(sim: Sim, when: str) -> None:
    sim.env["FLIGHT_CHANNEL_ID"] = "1002"
    sim.boot(when)
    for number, slug in enumerate((SLUG, MONITORS)):
        sim.site.add(Deal(1400000 + number, "Stary fotel", groups=(slug,), category="Dom"))


def feed_deal(number: int, published: str) -> Deal:
    return Deal(
        1400100 + number, f"Zasilacz {number}", published=published, groups=(),
        category="Elektronika",
    )


def show_in_feed(sim: Sim, *deals: Deal) -> None:
    """The feed shows the deals once, then thirty newer ones."""
    sim.site.add(*deals)
    sim.run_for(minutes=40)
    kept = [sim.sql("SELECT 1 FROM feed_deals WHERE thread_id = ?", deal.id) for deal in deals]
    require(all(kept), "the feed was not read")
    sim.site.add(*newcomers(30, sim.now.astimezone(WARSAW).strftime("%Y-%m-%d %H:%M")))


def morning(sim: Sim, day: str, hour: int = 9) -> None:
    sim.skip_to(f"{day} {hour - 1:02}:50")
    sim.run_until(f"{day} {hour:02}:40")


def counts(sim: Sim, *deals: Deal) -> list[int]:
    return [len(sim.discord.delivered(deal, channel=CHANNEL)) for deal in deals]


def digest_times(sim: Sim) -> list[str]:
    return [
        message.at.astimezone(WARSAW).strftime("%Y-%m-%d %H:%M")
        for message in sim.discord.sent(channel=CHANNEL)
    ]


def log_lines(sim: Sim, part: str) -> list[str]:
    return [r.getMessage() for r in sim.logged(logging.INFO) if part in r.getMessage()]


def covered(sim: Sim) -> str | None:
    [(stamp,)] = sim.sql("SELECT covered FROM digest_runs WHERE digest = 'category:1'")
    if stamp is None:
        return None
    return datetime.datetime.fromtimestamp(stamp, tz=WARSAW).strftime("%Y-%m-%d %H:%M")


def offline_sql(sim: Sim, statement: str, *params: Any) -> None:
    require(not sim.alive, "the bot still uses the database")
    conn = real_connect(str(sim.db_path))
    try:
        conn.execute(statement, params)
        conn.commit()
    finally:
        conn.close()


@pytest.mark.parametrize(
    ("start", "schedule", "posted", "after"),
    [
        pytest.param("2027-03-21", "weekly 02:30 # sunday", "2027-03-23", "2027-04-04", id="weekly"),
        pytest.param(
            "2027-03-14", "biweekly 02:30 # sunday", "2027-03-18", "2027-04-11", id="biweekly"
        ),
        pytest.param("2027-02-28", "monthly 02:30 # 28", "2027-03-05", "2027-04-28", id="monthly"),
    ],
)
def test_run_skipped_by_the_clock_change_loses_no_deal(
    sim: Sim, start: str, schedule: str, posted: str, after: str
) -> None:
    boot(sim, f"{start} 02:00")
    add_schedule(sim, f"{SLUG} {schedule.replace('#', f'<#{CHANNEL}>')} {WORDS}")
    sim.run_until(f"{start} 02:50")
    assert covered(sim) == f"{start} 02:30"
    target = feed_deal(1, f"{posted} 12:00")
    sim.skip_to(f"{posted} 12:05")
    show_in_feed(sim, target)
    sim.skip_to("2027-03-28 01:50")
    sim.run_until("2027-03-28 04:00")
    require(len(digest_times(sim)) == 1, f"digests left at {digest_times(sim)}")
    sim.skip_to(f"{after} 02:20")
    sim.run_until(f"{after} 03:00")
    assert counts(sim, target) == [1], f"digests left at {digest_times(sim)}"


def test_weekly_digest_paused_over_its_run(sim: Sim) -> None:
    boot(sim, f"{DAY} 08:00")
    add_schedule(sim, f"{SLUG} weekly 09:00 <#{CHANNEL}> tuesday {WORDS}")
    sim.run_until(f"{DAY} 10:00")
    target = feed_deal(1, f"{DAY} 10:00")
    show_in_feed(sim, target)
    sim.skip_to("2027-01-18 18:00")
    sim.say(2, f"p cat pause:{SLUG}", admin=True)
    sim.skip_to("2027-01-19 15:00")
    sim.say(2, f"p cat resume:{SLUG}", admin=True)
    morning(sim, "2027-01-26")
    assert counts(sim, target) == [1], f"digests left at {digest_times(sim)}"
    assert not log_lines(sim, "resumed")


def test_pause_of_two_months_brings_two_periods(sim: Sim) -> None:
    boot(sim, f"{DAY} 08:00")
    add_schedule(sim, f"{SLUG} weekly 09:00 <#{CHANNEL}> tuesday {WORDS}")
    sim.run_until(f"{DAY} 09:20")
    sim.say(2, f"p cat pause:{SLUG}", admin=True)
    sim.skip_to("2027-02-16 10:00")
    old, fresh = feed_deal(1, "2027-02-16 10:00"), feed_deal(2, "2027-02-27 10:00")
    show_in_feed(sim, old)
    sim.skip_to("2027-02-27 10:05")
    show_in_feed(sim, fresh)
    sim.skip_to("2027-03-12 12:00")
    sim.say(2, f"p cat resume:{SLUG}", admin=True)
    morning(sim, "2027-03-16")
    assert counts(sim, old, fresh) == [0, 1], f"digests left at {digest_times(sim)}"
    line = "category:1: resumed, deals posted before 2027-02-26 12:00 are left out"
    assert log_lines(sim, "resumed") == [line]


@pytest.mark.parametrize("known", [True, False], ids=["added", "before_the_upgrade"])
def test_first_words_after_fifty_days_bring_one_period(sim: Sim, known: bool) -> None:
    boot(sim, f"{DAY} 08:00")
    add_schedule(sim, f"{MONITORS} weekly 09:00 <#{CHANNEL}> tuesday")
    if not known:
        sim.kill()
        offline_sql(sim, "UPDATE digest_runs SET covered = NULL")
    deals = [
        feed_deal(1, "2027-01-20 10:00"),
        feed_deal(2, "2027-02-25 10:00"),
        feed_deal(3, "2027-02-27 10:00"),
    ]
    for deal in deals:
        sim.skip_to(deal.published or "")
        show_in_feed(sim, deal)
    sim.skip_to("2027-03-05 12:00")
    sim.say(2, f"p cat words:{MONITORS} zasilacz", admin=True)
    assert covered(sim) == "2027-02-27 12:00"
    morning(sim, "2027-03-09")
    # one period before the words were given is 02-26 12:00
    assert counts(sim, *deals) == [0, 0, 1], f"digests left at {digest_times(sim)}"


@pytest.mark.parametrize(
    ("slug", "words"),
    [(FLIGHTS, ""), (SLUG, WORDS)],
    ids=["starting_list", "own_words"],
)
def test_changed_words_keep_the_window(sim: Sim, slug: str, words: str) -> None:
    boot(sim, f"{DAY} 08:00")
    sim.site.add(
        Deal(1400002, "Lot do Rzymu", published=f"{DAY} 08:30", groups=(FLIGHTS,),
             category="Podróże")
    )
    add_schedule(sim, f"{slug} weekly 09:00 <#{CHANNEL}> tuesday {words}")
    sim.run_until(f"{DAY} 09:20")
    sim.skip_to("2027-01-18 18:00")
    sim.say(2, f"p cat words:{slug} lampa", admin=True)
    assert covered(sim) == f"{DAY} 09:00"


def test_manual_run_looks_back_over_the_week(sim: Sim) -> None:
    boot(sim, "2027-01-08 10:00")
    target = feed_deal(1, "2027-01-08 10:00")
    show_in_feed(sim, target)
    sim.skip_to(f"{DAY} 08:00")
    add_schedule(sim, f"{SLUG} weekly 09:00 <#{CHANNEL}> tuesday {WORDS}")
    sim.run_until(f"{DAY} 09:20")
    assert counts(sim, target) == [1]
    sim.skip_to("2027-01-13 10:00")
    # the feed and the flight group feed are asked first, 3 s apart
    sim.run_for(seconds=10)
    sim.say(2, f"p cat run:{SLUG}", admin=True)
    assert counts(sim, target) == [2], f"digests left at {digest_times(sim)}"


def test_manual_run_of_a_new_daily_digest_looks_back_a_week(sim: Sim) -> None:
    boot(sim, "2027-01-08 10:00")
    target = feed_deal(1, "2027-01-08 10:00")
    show_in_feed(sim, target)
    sim.skip_to(f"{DAY} 10:00")
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}> {WORDS}")
    sim.say(2, f"p cat run:{SLUG}", admin=True)
    assert counts(sim, target) == [1], f"digests left at {digest_times(sim)}"


def test_resuming_an_active_digest_changes_nothing(sim: Sim) -> None:
    boot(sim, f"{DAY} 08:00")
    add_schedule(sim, f"{SLUG} weekly 09:00 <#{CHANNEL}> tuesday {WORDS}")
    sim.run_until(f"{DAY} 09:20")
    sim.skip_to("2027-01-18 18:00")
    sim.say(2, f"p cat resume:{SLUG}", admin=True)
    assert covered(sim) == f"{DAY} 09:00"
    assert not log_lines(sim, "resumed")


@pytest.mark.parametrize(
    ("schedule", "back", "following"),
    [
        pytest.param("weekly 09:00 # tuesday", "2027-01-26 12:00", "2027-02-02", id="weekly"),
        pytest.param("daily 09:00 #", "2027-01-21 10:00", "2027-01-22", id="daily"),
    ],
)
def test_long_time_off_loses_no_deal(sim: Sim, schedule: str, back: str, following: str) -> None:
    boot(sim, f"{DAY} 08:00")
    add_schedule(sim, f"{SLUG} {schedule.replace('#', f'<#{CHANNEL}>', 1)} {WORDS}")
    sim.run_until(f"{DAY} 10:00")
    target = feed_deal(1, f"{DAY} 10:00")
    show_in_feed(sim, target)
    sim.skip_to(back)
    sim.run_for(minutes=30)
    assert counts(sim, target) == [1], f"digests left at {digest_times(sim)}"
    morning(sim, following)
    assert counts(sim, target) == [1], f"digests left at {digest_times(sim)}"


def test_new_digest_that_misses_its_first_run_reaches_back_a_period(sim: Sim) -> None:
    boot(sim, "2027-01-06 10:00")
    early, target = feed_deal(1, "2027-01-04 10:00"), feed_deal(2, "2027-01-06 10:00")
    show_in_feed(sim, early, target)
    sim.skip_to(f"{DAY} 08:00")
    add_schedule(sim, f"{SLUG} weekly 09:00 <#{CHANNEL}> tuesday {WORDS}")
    assert covered(sim) == "2027-01-06 08:00"
    sim.skip_to("2027-01-26 12:00")
    sim.run_for(minutes=30)
    assert counts(sim, early, target) == [0, 1], f"digests left at {digest_times(sim)}"


@pytest.mark.parametrize("known", [True, False], ids=["added", "before_the_upgrade"])
def test_first_biweekly_digest_reaches_back_two_weeks(sim: Sim, known: bool) -> None:
    boot(sim, "2027-01-02 10:00")
    target = feed_deal(1, "2027-01-02 10:00")
    show_in_feed(sim, target)
    sim.skip_to(f"{DAY} 08:00")
    add_schedule(sim, f"{SLUG} biweekly 09:00 <#{CHANNEL}> tuesday {WORDS}")
    if not known:
        sim.kill()
        offline_sql(sim, "UPDATE digest_runs SET covered = NULL")
        sim.boot(f"{DAY} 08:30")
        require(covered(sim) is None, "the covered time was made up")
    sim.run_until(f"{DAY} 09:20")
    assert counts(sim, target) == [1], f"digests left at {digest_times(sim)}"
    assert covered(sim) == f"{DAY} 09:00"


def test_deals_of_a_blocked_feed_come_after_its_first_read(sim: Sim) -> None:
    boot(sim, f"{DAY} 08:00")
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}> {WORDS}")
    sim.site.fail(403, "/rss/wszystkie")
    target = feed_deal(1, f"{DAY} 08:30")
    sim.site.add(target)
    before = covered(sim)
    for day in ("2027-01-12", "2027-01-13", "2027-01-14"):
        sim.run_until(f"{day} 09:20")
        assert len(log_lines(sim, f"run of {day} 09:00 done")) == 1
        assert covered(sim) == before, "a run without the feed counted as covered"
    sim.site.heal()
    sim.run_until("2027-01-15 09:20")
    assert counts(sim, target) == [1], f"digests left at {digest_times(sim)}"
    assert covered(sim) == "2027-01-15 09:00"


def test_seven_days_count_from_the_planned_run(sim: Sim) -> None:
    boot(sim, f"{DAY} 08:00")
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}> {WORDS}")
    sim.run_until(f"{DAY} 10:00")
    target = feed_deal(1, f"{DAY} 10:00")
    show_in_feed(sim, target)
    sim.discord.fail("send", 403, 50013, "Missing Permissions", channel=CHANNEL)
    for day in range(13, 20):
        morning(sim, f"2027-01-{day}")
    # more than seven days after the deal, less than seven before the planned run
    sim.run_until("2027-01-19 12:00")
    sim.discord.heal()
    sim.run_until("2027-01-19 12:20")
    assert counts(sim, target) == [1], f"expired: {log_lines(sim, 'expired for')}"


@pytest.mark.parametrize("value", [1e300, "soon", -5.0])
@pytest.mark.parametrize("column", ["next_run", "covered"])
def test_damaged_row_costs_no_digest(sim: Sim, column: str, value: Any) -> None:
    boot(sim, f"{DAY} 08:00")
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}> {WORDS}")
    add_schedule(sim, f"{MONITORS} daily 09:00 <#{CHANNEL}>")
    sim.kill()
    offline_sql(
        sim, f"UPDATE digest_runs SET {column} = ? WHERE digest = 'category:1'", value  # noqa: S608
    )
    sim.boot(f"{DAY} 08:50")
    sim.run_until(f"{DAY} 09:05")
    assert digest_times(sim) == [f"{DAY} 09:00"] * 2
    errors = [r.getMessage() for r in sim.logged(logging.ERROR)]
    assert len(errors) == 1, f"errors were {errors}"
    assert errors[0].startswith("category:1: unreadable planned run dropped: ")
    assert covered(sim) == f"{DAY} 09:00"


@pytest.mark.parametrize("case", ["paused", "off"])
def test_weekly_digest_keeps_a_deal_through_a_refused_and_a_skipped_run(
    sim: Sim, case: str
) -> None:
    boot(sim, "2027-01-05 08:00")
    add_schedule(sim, f"{SLUG} weekly 09:00 <#{CHANNEL}> tuesday {WORDS}")
    target = feed_deal(1, "2027-01-07 12:00")
    sim.skip_to("2027-01-07 12:05")
    show_in_feed(sim, target)
    sim.skip_to(f"{DAY} 08:50")
    sim.discord.fail("send", 403, 50013, "Missing Permissions", channel=CHANNEL)
    sim.run_until(f"{DAY} 09:05")
    require(not sim.discord.delivered(target, channel=CHANNEL), "the deal left while refused")
    if case == "paused":
        sim.say(2, f"p cat pause:{SLUG}", admin=True)
        sim.discord.heal()
        sim.run_until(f"{DAY} 10:00")
        sim.say(2, f"p cat resume:{SLUG}", admin=True)
    else:
        sim.kill()
        sim.discord.heal()
        sim.skip_to("2027-01-19 12:00")
    sim.run_until("2027-01-19 12:30")
    assert counts(sim, target) == [1], f"digests left at {digest_times(sim)}"


def test_row_without_a_matching_weekday_costs_no_digest(sim: Sim) -> None:
    boot(sim, f"{DAY} 08:00")
    add_schedule(sim, f"{SLUG} biweekly 09:00 <#{CHANNEL}> tuesday {WORDS}")
    add_schedule(sim, f"{MONITORS} daily 09:00 <#{CHANNEL}>")
    sim.kill()
    offline_sql(sim, "UPDATE digest_runs SET next_run = 0.0 WHERE digest = 'category:1'")
    sim.boot(f"{DAY} 08:50")
    sim.run_until(f"{DAY} 09:05")
    assert digest_times(sim) == [f"{DAY} 09:00"] * 2, f"digests left at {digest_times(sim)}"
    errors = [r.getMessage() for r in sim.logged(logging.ERROR)]
    assert len(errors) == 1, f"errors were {errors}"
    assert errors[0].startswith("category:1: unusable planned run, planned again: ")
    sim.site.add(feed_deal(1, "2027-01-26 07:00"))
    sim.skip_to("2027-01-26 08:50")
    sim.run_until("2027-01-26 09:10")
    expected = [f"{DAY} 09:00"] * 2 + ["2027-01-26 09:00"]
    assert digest_times(sim) == expected, f"digests left at {digest_times(sim)}"


@pytest.mark.parametrize("year", [2030, 9999])
def test_far_next_run_is_planned_again(sim: Sim, year: int) -> None:
    boot(sim, f"{DAY} 08:00")
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}> {WORDS}")
    sim.kill()
    offline_sql(
        sim,
        "UPDATE digest_runs SET next_run = ? WHERE digest = 'category:1'",
        datetime.datetime(year, 12, 31, 23, 30, tzinfo=datetime.timezone.utc).timestamp(),
    )
    sim.boot(f"{DAY} 08:50")
    sim.run_until(f"{DAY} 09:05")
    assert digest_times(sim) == [f"{DAY} 09:00"], f"digests left at {digest_times(sim)}"
    errors = [r.getMessage() for r in sim.logged(logging.ERROR)]
    assert len(errors) == 1, f"errors were {errors}"
    assert errors[0].startswith("category:1: unusable planned run, planned again: ")


def test_covered_in_2030_reaches_back_over_the_feed(sim: Sim) -> None:
    boot(sim, "2027-01-10 07:00")
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}> {WORDS}")
    target = feed_deal(1, "2027-01-10 07:30")
    show_in_feed(sim, target)
    sim.kill()
    offline_sql(
        sim,
        "UPDATE digest_runs SET covered = ? WHERE digest = 'category:1'",
        datetime.datetime(2030, 1, 1, tzinfo=datetime.timezone.utc).timestamp(),
    )
    sim.boot(f"{DAY} 08:50")
    sim.run_until(f"{DAY} 09:30")
    errors = [r.getMessage() for r in sim.logged(logging.ERROR)]
    assert not errors, f"errors were {errors}"
    assert counts(sim, target) == [1], f"digests left at {digest_times(sim)}"


def test_far_weekly_next_run_is_planned_again(sim: Sim) -> None:
    boot(sim, f"{DAY} 08:00")
    add_schedule(sim, f"{SLUG} weekly 09:00 <#{CHANNEL}> tuesday {WORDS}")
    target = feed_deal(1, "2027-01-11 09:00")
    show_in_feed(sim, target)
    sim.kill()
    far = datetime.datetime(2030, 1, 1, 8, 0, tzinfo=datetime.timezone.utc).timestamp()
    offline_sql(
        sim,
        "UPDATE digest_runs SET next_run = ?, covered = ? WHERE digest = 'category:1'",
        far,
        far,
    )
    offline_sql(
        sim,
        "UPDATE category_configs SET last_run = '2030-01-01 08:00:00' WHERE slug = ?",
        SLUG,
    )
    sim.boot(f"{DAY} 08:50")
    sim.run_until(f"{DAY} 09:05")
    assert digest_times(sim) == [f"{DAY} 09:00"], f"digests left at {digest_times(sim)}"
    assert counts(sim, target) == [1], f"digests left at {digest_times(sim)}"
    errors = [r.getMessage() for r in sim.logged(logging.ERROR)]
    assert len(errors) == 1, f"errors were {errors}"
    assert errors[0].startswith("category:1: unusable planned run, planned again: ")


def test_weekly_digest_keeps_a_deal_two_periods_and_a_day_old(sim: Sim) -> None:
    boot(sim, "2027-01-05 08:00")
    add_schedule(sim, f"{SLUG} weekly 09:00 <#{CHANNEL}> tuesday {WORDS}")
    target = feed_deal(1, "2027-01-05 08:00")
    show_in_feed(sim, target)
    sim.skip_to(f"{DAY} 08:50")
    sim.discord.fail("send", 403, 50013, "Missing Permissions", channel=CHANNEL)
    sim.run_until(f"{DAY} 09:05")
    require(not sim.discord.delivered(target, channel=CHANNEL), "the deal left while refused")
    sim.kill()
    sim.discord.heal()
    sim.skip_to("2027-01-19 12:00")
    sim.run_until("2027-01-19 12:30")
    assert counts(sim, target) == [1], f"digests left at {digest_times(sim)}"
