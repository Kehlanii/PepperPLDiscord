from __future__ import annotations

import logging
import sys
from datetime import date, timedelta
from typing import Any

import pytest
from support.clock import WARSAW, local
from support.pepper import Deal
from support.sim import Sim, require
from support.steps import add_schedule

SLUG = "podzespoly-komputerowe"
CHANNEL = 1001
OLD_ID = 1400000


def make_deal(
    deal_id: int = 1400001,
    *,
    title: str = "Procesor Ryzen 7",
    published: str = "2027-01-12 08:20",
    temperature: float = 300,
    groups: tuple[str, ...] = (SLUG,),
) -> Deal:
    return Deal(
        id=deal_id,
        title=title,
        published=published,
        temperature=temperature,
        groups=groups,
    )


def boot_sim(sim: Sim, when: str = "2027-01-12 08:00") -> Deal:
    sim.env["FLIGHT_CHANNEL_ID"] = "1002"
    sim.boot(when)
    booted = local(when)
    published = (booted - timedelta(days=10)).strftime("%Y-%m-%d %H:%M")
    old = Deal(OLD_ID, "Stary zasilacz", published=published, temperature=900)
    sim.site.add(old)
    return old


def skip_to(sim: Sim, when: str) -> None:
    if local(when) > sim.now:
        sim.skip_to(when)


def visit(sim: Sim, day: str, start: str = "08:50", end: str = "09:10") -> None:
    skip_to(sim, f"{day} {start}")
    sim.run_until(f"{day} {end}")


def digests(sim: Sim) -> list[Any]:
    return sim.discord.sent(channel=CHANNEL)


def test_daily_digest_delivers_deal_once(sim: Sim) -> None:
    boot_sim(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    target = make_deal()
    sim.site.add(target)
    for day in ("2027-01-12", "2027-01-13", "2027-01-14"):
        visit(sim, day)
    got = sim.discord.delivered(target, channel=CHANNEL)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times, expected 1"


def test_expired_deal_on_the_group_page_is_not_in_the_digest(sim: Sim) -> None:
    boot_sim(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    normal = make_deal()
    expired = Deal(
        1400002,
        "Fotel biurowy",
        temperature=300,
        published="2027-01-12 08:20",
        expired=True,
        category="Dom i mieszkanie",
    )
    sim.site.add(normal, expired)
    visit(sim, "2027-01-12")
    require(
        len(sim.discord.delivered(normal, channel=CHANNEL)) == 1,
        f"the normal deal {normal.id} was not delivered",
    )
    got = sim.discord.delivered(expired, channel=CHANNEL)
    assert not got, f"expired deal {expired.id} was delivered {len(got)} times"


@pytest.mark.parametrize("time", ["00:00", "23:59"])
def test_daily_schedule_across_midnight_delivers_once(sim: Sim, time: str) -> None:
    boot_sim(sim, "2027-01-12 23:00")
    add_schedule(sim, f"{SLUG} daily {time} <#{CHANNEL}>")
    target = make_deal(published="2027-01-12 22:00")
    sim.site.add(target)
    sim.run_until("2027-01-13 00:30")
    got = sim.discord.delivered(target, channel=CHANNEL)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times, expected 1"


def test_weekly_monday_digests_only_on_mondays(sim: Sim) -> None:
    boot_sim(sim)
    add_schedule(sim, f"{SLUG} weekly 09:00 <#{CHANNEL}> monday")
    monday_one = make_deal(1400001, published="2027-01-18 08:20")
    tuesday = make_deal(1400002, title="Karta graficzna RTX", published="2027-01-19 08:20")
    monday_two = make_deal(1400003, title="Monitor Dell", published="2027-01-25 08:20")
    sim.site.add(monday_one, tuesday, monday_two)
    for day in ("2027-01-18", "2027-01-19", "2027-01-25"):
        visit(sim, day)
    sent_days = sorted({message.at.date().isoformat() for message in digests(sim)})
    assert sent_days == ["2027-01-18", "2027-01-25"], f"weekly digests came on {sent_days}"
    for deal in (monday_one, monday_two, tuesday):
        got = sim.discord.delivered(deal, channel=CHANNEL)
        assert len(got) == 1, f"deal {deal.id} delivered {len(got)} times, expected 1"


@pytest.mark.parametrize("start", ["2027-03-15", "2027-10-25"])
def test_biweekly_monday_across_clock_change(sim: Sim, start: str) -> None:
    boot_sim(sim, f"{start} 08:00")
    add_schedule(sim, f"{SLUG} biweekly 09:00 <#{CHANNEL}> monday")
    first = date.fromisoformat(start)
    mondays = [first + timedelta(days=7 * week) for week in range(5)]
    deals = [
        make_deal(1400001 + index, published=f"{monday.isoformat()} 08:20")
        for index, monday in enumerate(mondays)
    ]
    sim.site.add(*deals)
    for monday in mondays:
        visit(sim, monday.isoformat())
    sent_days = sorted({message.at.date() for message in digests(sim)})
    assert sent_days == [mondays[0], mondays[2], mondays[4]], f"digests came on {sent_days}"
    delivered = [len(sim.discord.delivered(deal, channel=CHANNEL)) for deal in deals]
    assert delivered == [1, 1, 1, 1, 1], f"delivered deals were {delivered}"


@pytest.mark.parametrize("day", ["2027-03-28", "2027-10-31"])
def test_daily_digest_on_clock_change_day_is_timely(sim: Sim, day: str) -> None:
    boot_sim(sim, f"{day} 08:00")
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    target = make_deal(published=f"{day} 08:20")
    sim.site.add(target)
    visit(sim, day)
    messages = digests(sim)
    require(len(messages) == 1, f"{len(messages)} digests sent on {day}, expected 1")
    at = messages[0].at.astimezone(WARSAW)
    assert local(f"{day} 08:55") <= at <= local(f"{day} 09:05"), f"digest left at {at}"
    got = sim.discord.delivered(target, channel=CHANNEL)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times, expected 1"


def test_daily_0230_on_the_day_without_0230(sim: Sim) -> None:
    boot_sim(sim, "2027-03-28 01:30")
    add_schedule(sim, f"{SLUG} daily 02:30 <#{CHANNEL}>")
    target = make_deal(published="2027-03-28 01:00")
    sim.site.add(target)
    sim.run_until("2027-03-28 05:00")
    sent_on_day = [
        message
        for message in digests(sim)
        if message.at.astimezone(WARSAW).date() == date(2027, 3, 28)
    ]
    assert len(sent_on_day) <= 1, (
        f"{len(sent_on_day)} digests were sent on 2027-03-28, expected at most 1"
    )
    skip_to(sim, "2027-03-29 02:20")
    sim.run_until("2027-03-29 03:00")
    got = sim.discord.delivered(target, channel=CHANNEL)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times, expected 1"


def test_min_temperature_filters_until_deal_warms(sim: Sim) -> None:
    boot_sim(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}> min:100")
    target = make_deal(temperature=50)
    sim.site.add(target)
    visit(sim, "2027-01-12")
    require(len(digests(sim)) == 1, "no digest was sent on the first day")
    require(not sim.discord.delivered(target, channel=CHANNEL), "a cold deal was delivered")
    target.temperature = 150
    visit(sim, "2027-01-13")
    got = sim.discord.delivered(target, channel=CHANNEL)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times, expected 1"


def test_restart_inside_window_does_not_repeat_digest(sim: Sim) -> None:
    boot_sim(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    target = make_deal()
    sim.site.add(target)
    sim.skip_to("2027-01-12 08:50")
    sim.run_until("2027-01-12 09:01:00")
    require(
        len(sim.discord.delivered(target, channel=CHANNEL)) == 1,
        "the digest was not sent inside the window",
    )
    sim.kill()
    sim.boot("2027-01-12 09:01:20")
    sim.run_until("2027-01-12 09:10")
    got = sim.discord.delivered(target, channel=CHANNEL)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times, expected 1"


def test_refused_digest_is_delivered_next_day(sim: Sim) -> None:
    boot_sim(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    target = make_deal()
    sim.site.add(target)
    sim.discord.fail("send", 403, 50013, "Missing Permissions")
    visit(sim, "2027-01-12")
    require("send" in sim.discord.fault_hits, "the planned send fault was never hit")
    require(not sim.discord.delivered(target, channel=CHANNEL), "a refused digest was delivered")
    sim.discord.heal()
    visit(sim, "2027-01-13")
    got = sim.discord.delivered(target, channel=CHANNEL)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times, expected 1"


def test_bot_started_before_schedule_sends_digest(sim: Sim) -> None:
    boot_sim(sim, "2027-01-12 08:55")
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    target = make_deal(published="2027-01-12 08:20")
    sim.site.add(target)
    visit(sim, "2027-01-12")
    got = sim.discord.delivered(target, channel=CHANNEL)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times, expected 1"


@pytest.mark.parametrize(
    "extra",
    [
        pytest.param(9, id="control"),
        pytest.param(13, id="thirteen"),
    ],
)
def test_overflowing_digest_shows_every_deal_the_same_morning(sim: Sim, extra: int) -> None:
    """C1: every deal counted in the digest is shown in that morning's messages."""
    old = boot_sim(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    deals = [
        make_deal(1400001 + index, temperature=300 + index, published="2027-01-12 08:20")
        for index in range(extra)
    ]
    sim.site.add(*deals)
    visit(sim, "2027-01-12")
    messages = digests(sim)
    expected_messages = 1 if extra == 9 else 2
    counts = {deal.id: len(sim.discord.delivered(deal, channel=CHANNEL)) for deal in [old, *deals]}
    wrong = {deal_id: count for deal_id, count in counts.items() if count != 1}
    assert (len(messages), wrong) == (expected_messages, {}), (
        f"{len(messages)} digest messages were sent for {extra + 1} deals, expected "
        f"{expected_messages}, and deals were delivered {wrong} times"
    )


@pytest.mark.parametrize(
    "second_time",
    [
        pytest.param("08:40", id="control"),
        pytest.param(
            "09:00:30",
            id="late_deal",
        ),
    ],
)
def test_single_schedule_time_sends_one_digest(sim: Sim, second_time: str) -> None:
    """C2: one schedule time produces exactly one digest that morning."""
    boot_sim(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    first = make_deal(1400001, published="2027-01-12 08:20")
    second = make_deal(1400002, title="Karta graficzna RTX", published=f"2027-01-12 {second_time}")
    sim.site.add(first, second)
    visit(sim, "2027-01-12")
    messages = digests(sim)
    assert len(messages) == 1, f"{len(messages)} digests were sent for one 09:00 schedule"


def test_digest_waits_for_scheduled_time(sim: Sim) -> None:
    """C3: a 09:00 digest is not sent before 09:00."""
    boot_sim(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    sim.site.add(make_deal())
    visit(sim, "2027-01-12")
    messages = digests(sim)
    require(messages, "no digest was sent")
    first = messages[0].at.astimezone(WARSAW)
    assert first >= local("2027-01-12 09:00"), f"digest left at {first:%H:%M:%S}, before 09:00"


@pytest.mark.parametrize(
    "fault",
    [
        pytest.param(None, id="control"),
        pytest.param(
            "site_403",
            id="site_403",
        ),
        pytest.param(
            "send_500",
            id="send_500",
        ),
    ],
)
def test_failure_inside_window_is_retried_same_day(sim: Sim, fault: str | None) -> None:
    """C4: a weekly digest lost to a brief outage is still sent that day."""
    boot_sim(sim)
    add_schedule(sim, f"{SLUG} weekly 09:00 <#{CHANNEL}> tuesday")
    target = make_deal()
    sim.site.add(target)
    if fault == "site_403":
        sim.site.fail(403)
    skip_to(sim, "2027-01-12 08:50")
    if fault == "send_500":
        sim.discord.fail("send", 500)
    sim.run_until("2027-01-12 09:20")
    if fault == "site_403":
        require(
            any(request.status == 403 for request in sim.site.requests),
            "the site outage was never hit",
        )
    elif fault == "send_500":
        require("send" in sim.discord.fault_hits, "the Discord outage was never hit")
    if fault is not None:
        require(not digests(sim), "a digest was sent before the outage was healed")
    sim.site.heal()
    sim.discord.heal()
    sim.run_until("2027-01-12 23:00")
    got = sim.discord.delivered(target, channel=CHANNEL)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times, expected 1"


@pytest.mark.parametrize(
    "boot_at",
    [
        pytest.param("2027-01-13 08:56", id="control"),
        pytest.param(
            "2027-01-13 09:10",
            id="after_window",
        ),
    ],
)
def test_restart_crossing_window_still_delivers(sim: Sim, boot_at: str) -> None:
    """C5: a daily digest survives a restart that crosses its scheduled time."""
    boot_sim(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    first = make_deal(1400001, published="2027-01-12 08:20")
    sim.site.add(first)
    visit(sim, "2027-01-12")
    sent_days = {message.at.astimezone(WARSAW).date() for message in digests(sim)}
    require(date(2027, 1, 12) in sent_days, "no digest was sent on 2027-01-12")
    target = make_deal(1400002, title="Karta graficzna RTX", published="2027-01-13 08:20")
    sim.site.add(target)
    skip_to(sim, "2027-01-13 08:50")
    sim.kill()
    sim.boot(boot_at)
    sim.run_until("2027-01-13 23:00")
    got = sim.discord.delivered(target, channel=CHANNEL)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times, expected 1"


@pytest.mark.parametrize(
    "slow",
    [
        pytest.param(False, id="control"),
        pytest.param(
            True,
            id="slow_groups",
        ),
    ],
)
def test_slow_groups_do_not_miss_later_schedule(sim: Sim, slow: bool) -> None:
    """C6: slow groups do not prevent a 09:05 digest from being sent."""
    boot_sim(sim)
    for index in range(1, 20):
        slug = f"wolna-{index}"
        sim.site.add(
            Deal(
                id=1400100 + index,
                title=f"Okazja {slug}",
                published="2027-01-02 08:00",
                temperature=800,
                groups=(slug,),
            )
        )
        add_schedule(sim, f"{slug} daily 09:00 <#{CHANNEL}>")
    add_schedule(sim, f"{SLUG} daily 09:05 <#{CHANNEL}>")
    target = make_deal()
    sim.site.add(target)
    skip_to(sim, "2027-01-12 08:50")
    if slow:
        sim.site.timeout("/grupa/wolna-")
    sim.run_until("2027-01-12 13:00")
    if slow:
        require(
            any(request.status == 0 for request in sim.site.requests),
            "no slow group request timed out",
        )
    got = sim.discord.delivered(target, channel=CHANNEL)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times, expected 1"


def test_many_slow_groups_do_not_delay_a_later_digest(sim: Sim) -> None:
    boot_sim(sim, "2027-01-12 07:00")
    sim.monkeypatch.setattr(sys.modules["utils.config"].Config, "MAX_CATEGORIES_PER_GUILD", 60)
    for index in range(1, 46):
        slug = f"wolna-{index}"
        sim.site.add(
            Deal(
                id=1400100 + index,
                title=f"Okazja {slug}",
                published="2027-01-02 08:00",
                temperature=800,
                groups=(slug,),
            )
        )
        # `p cat list`, which add_schedule checks with, cannot show this many
        sim.say(2, f"p cat add:{slug} daily 09:00 <#{CHANNEL}>", admin=True)
    sim.say(2, f"p cat add:{SLUG} daily 09:05 <#{CHANNEL}>", admin=True)
    added = sim.sql("SELECT COUNT(*) FROM category_configs")
    require(added == [(46,)], f"{added} schedules were added, expected 46")
    target = make_deal()
    sim.site.add(target)
    sim.run_until("2027-01-12 08:50")
    sim.site.timeout("/grupa/wolna-")
    sim.run_until("2027-01-12 09:12")
    require(
        any(request.status == 0 for request in sim.site.requests),
        "no slow group request timed out",
    )
    got = sim.discord.delivered(target, channel=CHANNEL)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times, expected 1"
    at = got[0].at.astimezone(WARSAW)
    assert local("2027-01-12 09:05") <= at <= local("2027-01-12 09:06:30"), f"digest left at {at}"


def test_page_down_at_nine_is_asked_again_now_and_then(sim: Sim) -> None:
    boot_sim(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    target = make_deal(title="Monitor Dell")
    sim.site.add(target)
    sim.run_until("2027-01-12 08:55")
    sim.site.fail(503, "/grupa")
    sim.run_until("2027-01-12 09:40")
    require(not digests(sim), "a digest was sent while the page was down")
    sim.site.heal()
    sim.run_until("2027-01-12 12:00")
    got = sim.discord.delivered(target, channel=CHANNEL)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times, expected 1"
    assert got[0].at.astimezone(WARSAW) <= local("2027-01-12 10:00"), f"left at {got[0].at}"
    tries = [
        request.at
        for request in sim.site.requests
        if request.path_qs == f"/grupa/{SLUG}"
        and local("2027-01-12 09:00") <= request.at <= local("2027-01-12 09:46")
    ]
    assert 2 <= len(tries) <= 4, f"the page was asked {len(tries)} times: {tries}"
    gaps = [later - earlier for earlier, later in zip(tries, tries[1:], strict=False)]
    assert min(gaps) >= timedelta(minutes=14), f"gaps between the tries were {gaps}"


def test_paused_digest_waits_for_the_next_planned_time(sim: Sim) -> None:
    boot_sim(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    target = make_deal()
    sim.site.add(target)
    sim.say(2, f"p cat pause:{SLUG}", admin=True)
    sim.run_until("2027-01-12 09:30")
    sim.say(2, f"p cat resume:{SLUG}", admin=True)
    sim.run_until("2027-01-12 12:00")
    require(not digests(sim), "a run missed while paused was made up")
    visit(sim, "2027-01-13")
    got = sim.discord.delivered(target, channel=CHANNEL)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times, expected 1"


def test_resuming_an_active_digest_keeps_the_due_run(sim: Sim) -> None:
    boot_sim(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    target = make_deal()
    sim.site.add(target)
    sim.discord.fail("send", 403, 50013, "Missing Permissions", channel=CHANNEL)
    sim.run_until("2027-01-12 09:05")
    require("send" in sim.discord.fault_hits, "the planned send fault was never hit")
    sim.discord.heal()
    sim.say(2, f"p cat resume:{SLUG}", admin=True)
    sim.run_until("2027-01-12 09:25")
    got = sim.discord.delivered(target, channel=CHANNEL)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times, expected 1"


def test_broken_schedule_row_does_not_stop_the_others(sim: Sim) -> None:
    boot_sim(sim)
    other = Deal(1400500, "Lampa", published="2027-01-02 08:00", groups=("lampy",))
    sim.site.add(other)
    add_schedule(sim, f"lampy daily 09:00 <#{CHANNEL}>")
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    target = make_deal()
    sim.site.add(target)

    async def break_row(bot: Any) -> None:
        async with bot.db.transaction() as conn:
            await conn.execute(
                "UPDATE category_configs SET schedule_time = '25:00' WHERE slug = 'lampy'"
            )

    sim.call(break_row)
    sim.run_until("2027-01-12 09:10")
    got = sim.discord.delivered(target, channel=CHANNEL)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times, expected 1"
    require(not sim.discord.delivered(other, channel=CHANNEL), "the broken digest was sent")
    errors = [record.getMessage() for record in sim.logged(logging.ERROR)]
    assert len(errors) == 1, f"errors were {errors}"
    assert "lampy" in errors[0], f"the error does not name the digest: {errors[0]}"


@pytest.mark.parametrize(
    "outage",
    [
        pytest.param(False, id="control"),
        pytest.param(True, id="discord_outage"),
    ],
)
def test_discord_outage_does_not_disable_schedule(sim: Sim, outage: bool) -> None:
    """C7: a daily schedule recovers after a transient Discord outage."""
    boot_sim(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    first = make_deal(1400001, published="2027-01-13 08:20")
    second = make_deal(1400002, title="Karta graficzna RTX", published="2027-01-14 08:20")
    sim.site.add(first, second)
    if outage:
        sim.discord.guild_available = False
        sim.discord.fail("fetch_channel", 503)
        sim.discord.fail("send", 503, channel=CHANNEL)
    sim.kill()
    sim.boot("2027-01-13 08:50")
    if outage:
        sim.run_until("2027-01-13 09:10")
        require(not digests(sim), "a digest was sent while the outage lasted")
    else:
        sim.run_until("2027-01-13 08:55")
    sim.discord.heal()
    sim.discord.restore_guild()
    sim.run_until("2027-01-13 09:30")
    visit(sim, "2027-01-14")
    got = sim.discord.delivered(second, channel=CHANNEL)
    assert len(got) == 1, f"deal {second.id} delivered {len(got)} times, expected 1"


MONTHLY_DAYS = {
    28: [date(2027, month, 28) for month in range(1, 5)],
    29: [date(2027, 1, 29), date(2027, 2, 28), date(2027, 3, 29), date(2027, 4, 29)],
    30: [date(2027, 1, 30), date(2027, 2, 28), date(2027, 3, 30), date(2027, 4, 30)],
    31: [date(2027, 1, 31), date(2027, 2, 28), date(2027, 3, 31), date(2027, 4, 30)],
}


@pytest.mark.parametrize(
    "day_of_month",
    [
        pytest.param(28, id="control"),
        pytest.param(29, id="day_29"),
        pytest.param(30, id="day_30"),
        pytest.param(31, id="day_31"),
    ],
)
def test_monthly_schedule_runs_every_month_on_the_right_day(sim: Sim, day_of_month: int) -> None:
    """C8: every month gets a monthly digest even when the chosen day is missing."""
    boot_sim(sim)
    add_schedule(sim, f"{SLUG} monthly 09:00 <#{CHANNEL}> {day_of_month}")
    deals = [
        make_deal(1400001, published="2027-01-12 12:00"),
        make_deal(1400002, title="Karta graficzna RTX", published="2027-02-01 12:00"),
        make_deal(1400003, title="Monitor Dell", published="2027-03-01 12:00"),
        make_deal(1400004, title="Dysk SSD", published="2027-04-01 12:00"),
    ]
    sim.site.add(*deals)
    visits: list[date] = []
    for month in range(1, 5):
        for day_number in (28, 29, 30, 31):
            try:
                visits.append(date(2027, month, day_number))
            except ValueError:
                pass
        visits.append(date(2027, month + 1, 1))
    for day in visits:
        visit(sim, day.isoformat())
    sent_days = sorted({message.at.date() for message in digests(sim)})
    expected_days = MONTHLY_DAYS[day_of_month]
    assert sent_days == expected_days, (
        f"monthly digests on day {day_of_month} came on "
        f"{[day.isoformat() for day in sent_days]}, expected "
        f"{[day.isoformat() for day in expected_days]}"
    )


@pytest.mark.parametrize(
    "bridge",
    [
        pytest.param(True, id="control"),
        pytest.param(
            False,
            id="empty_run",
        ),
    ],
)
def test_biweekly_rhythm_survives_empty_run(sim: Sim, bridge: bool) -> None:
    """C9: biweekly digests stay fourteen days apart even after an empty run."""
    boot_sim(sim)
    add_schedule(sim, f"{SLUG} biweekly 09:00 <#{CHANNEL}> monday")
    deals = [
        make_deal(1400001, published="2027-01-18 08:20"),
        make_deal(1400002, title="Karta graficzna RTX", published="2027-02-07 08:20"),
    ]
    if bridge:
        deals.append(make_deal(1400003, title="Monitor Dell", published="2027-01-31 08:20"))
    sim.site.add(*deals)
    for day in ("2027-01-18", "2027-01-25", "2027-02-01", "2027-02-08", "2027-02-15"):
        visit(sim, day)
    days = sorted({message.at.date() for message in digests(sim)})
    require(days, "no digest was ever sent")
    first = days[0]
    off = [day.isoformat() for day in days if (day - first).days % 14]
    second = sim.discord.delivered(deals[1], channel=CHANNEL)
    arrived = second[-1].at.date() if second else None
    problems: list[str] = []
    if off:
        problems.append(f"off-rhythm days {off} among {[day.isoformat() for day in days]}")
    if arrived is None or arrived > date(2027, 2, 15):
        problems.append(f"deal {deals[1].id} arrived {arrived} after 2027-02-15")
    assert not problems, "; ".join(problems)


@pytest.mark.parametrize(
    "manual",
    [
        pytest.param(False, id="control"),
        pytest.param(True, id="manual_run"),
    ],
)
def test_manual_run_does_not_postpone_schedule(sim: Sim, manual: bool) -> None:
    """C10: a manual run does not push the next scheduled digest back."""
    boot_sim(sim)
    add_schedule(sim, f"{SLUG} biweekly 09:00 <#{CHANNEL}> monday")
    first = make_deal(1400001, published="2027-01-18 08:20")
    later = make_deal(1400002, title="Karta graficzna RTX", published="2027-01-31 08:20")
    sim.site.add(first, later)
    visit(sim, "2027-01-18")
    require(sim.discord.delivered(first, channel=CHANNEL), "the first digest was not sent")
    if manual:
        skip_to(sim, "2027-01-27 12:00")
        # the feed and the flight page are asked first, 3 s apart
        sim.run_for(seconds=10)
        before = len(digests(sim))
        sim.say(2, f"p cat run:{SLUG}", admin=True)
        require(len(digests(sim)) == before + 1, "the manual run sent no digest")
    visit(sim, "2027-02-01")
    got = sim.discord.delivered(later, channel=CHANNEL)
    assert len(got) == 1, f"deal {later.id} delivered {len(got)} times, expected 1"


@pytest.mark.parametrize(
    "day",
    [
        pytest.param("2027-10-30", id="control"),
        pytest.param(
            "2027-10-31",
            id="fall_back",
        ),
    ],
)
def test_repeated_hour_sends_one_digest(sim: Sim, day: str) -> None:
    """C12: a daily digest runs once on the day clocks go back."""
    boot_sim(sim, f"{day} 00:30")
    add_schedule(sim, f"{SLUG} daily 02:30 <#{CHANNEL}>")
    early = make_deal(1400001, published=f"{day} 00:10")
    late = make_deal(1400002, title="Karta graficzna RTX", published=f"{day} 02:45")
    sim.site.add(early, late)
    sim.run_until(f"{day} 05:00")
    messages = digests(sim)
    assert len(messages) == 1, f"{len(messages)} digests were sent on {day}, expected 1"


@pytest.mark.parametrize(
    "hot_count",
    [
        pytest.param(19, id="control"),
        pytest.param(
            20,
            id="twenty_hot",
        ),
    ],
)
def test_target_below_top_twenty_is_delivered(sim: Sim, hot_count: int) -> None:
    """C13: a deal cooler than the twenty hottest deals is still delivered."""
    boot_sim(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    hot = [
        make_deal(
            1400001 + index,
            title=f"Goraca okazja {index}",
            published="2027-01-11 08:20",
            temperature=500 + index,
        )
        for index in range(hot_count - 1)
    ]
    target = make_deal(
        1400100, title="Chlodny zasilacz", published="2027-01-13 08:20", temperature=300
    )
    sim.site.add(*hot, target)
    for day in ("2027-01-12", "2027-01-13", "2027-01-14"):
        visit(sim, day)
    got = sim.discord.delivered(target, channel=CHANNEL)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times, expected 1"


@pytest.mark.parametrize(
    "later",
    [
        pytest.param("2027-02-05", id="control"),
        pytest.param("2027-02-13", id="after_cleanup"),
    ],
)
def test_listed_deal_is_not_delivered_again_after_a_month(sim: Sim, later: str) -> None:
    """C14: a deal already delivered is not sent again a month later."""
    boot_sim(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    target = make_deal()
    sim.site.add(target)
    visit(sim, "2027-01-12")
    require(
        len(sim.discord.delivered(target, channel=CHANNEL)) == 1,
        "the deal was not delivered on the first morning",
    )
    between: tuple[str, ...]
    if later == "2027-02-13":
        between = ("2027-01-19", "2027-01-26", "2027-02-02", "2027-02-05", "2027-02-09")
    else:
        between = ("2027-01-19", "2027-01-26", "2027-02-02")
    for day in between:
        visit(sim, day)
    visit(sim, later)
    got = sim.discord.delivered(target, channel=CHANNEL)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times, expected 1"


@pytest.mark.parametrize(
    ("status", "code", "message", "expected"),
    [
        pytest.param(404, 10003, "Unknown Channel", "disabled", id="unknown_channel"),
        pytest.param(403, 50013, "Missing Permissions", "active", id="missing_permissions"),
    ],
)
def test_digest_channel_fault_sets_the_status(
    sim: Sim, status: int, code: int, message: str, expected: str
) -> None:
    boot_sim(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    target = make_deal()
    sim.site.add(target)
    sim.discord.fail("fetch_channel", status, code, message)
    sim.discord.fail("send", status, code, message)
    skip_to(sim, "2027-01-12 08:50")
    sim.run_until("2027-01-12 09:10")
    require(
        "fetch_channel" in sim.discord.fault_hits or "send" in sim.discord.fault_hits,
        f"the planned channel fault was never hit: {sim.discord.fault_hits}",
    )
    rows = sim.sql("SELECT status FROM category_configs WHERE slug = ?", SLUG)
    assert rows == [(expected,)], (
        f"after a {status} ({code}) digest send the category status was {rows}, expected "
        f"{expected}"
    )


def test_digest_rows_name_the_message_that_shows_the_deal(sim: Sim) -> None:
    old = boot_sim(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    deals = [
        make_deal(1400001 + index, title=f"Okazja numer {index}", published="2027-01-12 08:20")
        for index in range(12)
    ]
    sim.site.add(*deals)
    visit(sim, "2027-01-12")
    messages = {message.id: message for message in digests(sim)}
    require(len(messages) == 2, f"{len(messages)} digest messages were sent, expected 2")
    rows = sim.sql(
        "SELECT thread_id, message_id FROM deliveries "
        "WHERE recipient LIKE 'category:%' AND state = 'sent' ORDER BY thread_id"
    )
    expected_ids = sorted({old.id, *(deal.id for deal in deals)})
    require(
        len(rows) == len(expected_ids),
        f"deliveries held {len(rows)} sent rows for {len(expected_ids)} deals, expected 13",
    )
    wrong = [
        (thread_id, message_id)
        for thread_id, message_id in rows
        if message_id not in messages or not messages[message_id].shows(thread_id)
    ]
    assert not wrong, (
        f"sent rows {wrong} do not hold the id of a digest message showing the deal; "
        f"digest message ids were {sorted(messages)}"
    )
    ids = sorted(thread_id for thread_id, _ in rows)
    assert ids == expected_ids, f"deliveries named deals {ids}, expected {expected_ids}"


def test_manual_run_touches_no_schedule_state(sim: Sim) -> None:
    boot_sim(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    target = make_deal(published="2027-01-12 07:00")
    sim.site.add(target)
    sim.run_for(minutes=6)
    queries = (
        "SELECT last_run FROM category_configs WHERE slug = ?",
        "SELECT COUNT(*) FROM category_stats",
        "SELECT COUNT(*) FROM deliveries",
    )

    def snapshot() -> list[list[tuple[Any, ...]]]:
        return [sim.sql(query, SLUG) if "?" in query else sim.sql(query) for query in queries]

    before = snapshot()
    sim.say(2, f"p cat run:{SLUG}", admin=True)
    require(
        len(sim.discord.delivered(target, channel=CHANNEL)) == 1,
        "the manual run sent no digest",
    )
    after = snapshot()
    assert after == before, (
        f"a manual run changed last_run, category_stats and deliveries from {before} to {after}"
    )


def test_refused_deal_goes_out_when_the_next_page_is_blocked(sim: Sim) -> None:
    boot_sim(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    target = make_deal()
    sim.site.add(target)
    sim.discord.fail("send", 403, 50013, "Missing Permissions", channel=CHANNEL)
    visit(sim, "2027-01-12")
    require("send" in sim.discord.fault_hits, "the planned send fault was never hit")
    require(not sim.discord.delivered(target, channel=CHANNEL), "a refused digest was delivered")
    sim.discord.heal()
    sim.site.fail(403, "/grupa")
    visit(sim, "2027-01-13")
    require(
        any(request.status == 403 for request in sim.site.requests),
        "the group page fault was never hit",
    )
    got = sim.discord.delivered(target, channel=CHANNEL)
    assert len(got) == 1, (
        f"deal {target.id} delivered {len(got)} times with the next day's page blocked, expected 1"
    )


def test_startup_flush_does_not_move_a_biweekly_digest(sim: Sim) -> None:
    boot_sim(sim)
    add_schedule(sim, f"{SLUG} biweekly 09:00 <#{CHANNEL}> monday")
    first = make_deal(1400001, published="2027-01-18 08:20")
    later = make_deal(1400002, title="Karta graficzna RTX", published="2027-01-31 08:20")
    sim.site.add(first, later)
    sim.discord.fail("send", 503)
    visit(sim, "2027-01-18")
    require("send" in sim.discord.fault_hits, "the planned send fault was never hit")
    sim.discord.heal()
    skip_to(sim, "2027-01-21 12:00")
    require(sim.discord.delivered(first, channel=CHANNEL), "the leftover did not arrive")
    visit(sim, "2027-02-01")
    got = sim.discord.delivered(later, channel=CHANNEL)
    days = [message.at.date().isoformat() for message in got]
    assert days == ["2027-02-01"], f"deal {later.id} arrived on {days}, expected 2027-02-01"
