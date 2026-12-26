from __future__ import annotations

import datetime
from typing import Any

import pytest
from support.clock import WARSAW, local
from support.marks import failing
from support.pepper import Deal
from support.sim import Sim, require

FLIGHT_CHANNEL = 1002
DEALS_CHANNEL = 1001
SLUG = "bilety-lotnicze"
MORNING_START = "07:30"
MORNING_END = "10:30"
LONG_TITLE = ("Lotnicza okazja " * 9)[:140]
LONG_SLUG = ("bilety-lotnicze-" * 9)[:131]

F1 = "F1: marked as sent before Discord accepts the digest"
F2 = "F2: shows ten, marks all"
F3 = "F3: a crash after marking loses the digest without a trace"
F4 = "F4: the hour is taken as UTC"
F5 = "F5: the .env file is read after the settings were fixed"
F6 = "F6: one failed morning is not made up the same day"
F7 = "F7: only the first twenty deals of the page are read"
F8 = "F8: history is deleted after 30 days"


def flight_deal(
    deal_id: int = 1400001,
    *,
    title: str = "Lot do Rzymu",
    published: str = "2027-01-12 06:00",
    temperature: float = 300,
    slug: str | None = None,
) -> Deal:
    return Deal(
        id=deal_id,
        title=title,
        published=published,
        temperature=temperature,
        groups=(SLUG,),
        slug=slug,
    )


def boot_sim(sim: Sim, when: str = "2027-01-12 07:30") -> None:
    sim.env["FLIGHT_CHANNEL_ID"] = str(FLIGHT_CHANNEL)
    sim.boot(when)


def visit(sim: Sim, day: str, start: str = MORNING_START, end: str = MORNING_END) -> None:
    if local(f"{day} {start}") > sim.now:
        sim.skip_to(f"{day} {start}")
    sim.run_until(f"{day} {end}")


def digests(sim: Sim) -> list[Any]:
    return sim.discord.sent(channel=FLIGHT_CHANNEL)


def test_flight_deal_delivered_once_over_three_mornings(sim: Sim) -> None:
    boot_sim(sim)
    first = flight_deal()
    second = flight_deal(1400002, title="Lot do Paryza", published="2027-01-13 06:00")
    sim.site.add(first, second)
    for day in ("2027-01-12", "2027-01-13", "2027-01-14"):
        visit(sim, day)
    counts = {
        deal.id: len(sim.discord.delivered(deal, channel=FLIGHT_CHANNEL))
        for deal in (first, second)
    }
    assert counts == {first.id: 1, second.id: 1}, f"deals were delivered {counts} times"


def test_restart_after_digest_does_not_repeat(sim: Sim) -> None:
    boot_sim(sim)
    target = flight_deal()
    sim.site.add(target)
    sim.run_until("2027-01-12 10:30")
    require(
        len(sim.discord.delivered(target, channel=FLIGHT_CHANNEL)) == 1,
        "the digest was not sent before the restart",
    )
    sim.kill()
    sim.boot("2027-01-12 10:40")
    sim.run_until("2027-01-12 12:00")
    got = sim.discord.delivered(target, channel=FLIGHT_CHANNEL)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times after restart, expected 1"


@pytest.mark.parametrize("day", ["2027-03-28", "2027-10-31"])
def test_one_digest_on_clock_change_day(sim: Sim, day: str) -> None:
    boot_sim(sim, f"{day} 07:30")
    target = flight_deal(published=f"{day} 00:10")
    sim.site.add(target)
    sim.run_until(f"{day} 10:30")
    messages = digests(sim)
    got = sim.discord.delivered(target, channel=FLIGHT_CHANNEL)
    assert (len(messages), len(got)) == (1, 1), (
        f"on {day} {len(messages)} digests were sent and deal {target.id} shown {len(got)} times"
    )


def test_long_deals_are_accepted_by_discord(sim: Sim) -> None:
    boot_sim(sim)
    deals = [flight_deal(1400001 + index, title=LONG_TITLE, slug=LONG_SLUG) for index in range(10)]
    sim.site.add(*deals)
    visit(sim, "2027-01-12")
    missing = [deal.id for deal in deals if not sim.discord.delivered(deal, channel=FLIGHT_CHANNEL)]
    assert (len(sim.discord.refused), missing) == (0, []), (
        f"{len(sim.discord.refused)} messages were refused, deals {missing} were not shown"
    )


@pytest.mark.parametrize(
    "fault",
    [
        pytest.param(None, id="control"),
        pytest.param(("send", 500, 0, ""), marks=failing(F1), id="send_500"),
        pytest.param(("send", 403, 50013, "Missing Permissions"), marks=failing(F1), id="send_403"),
    ],
)
def test_refused_digest_is_delivered_later(
    sim: Sim, fault: tuple[str, int, int, str] | None
) -> None:
    """F1: a digest Discord refused is still delivered on a later flight morning."""
    boot_sim(sim, "2027-01-12 07:00")
    target = flight_deal()
    sim.site.add(target)
    if fault is not None:
        sim.discord.fail(*fault)
    sim.run_until("2027-01-12 10:40")
    if fault is not None:
        require("send" in sim.discord.fault_hits, "the planned send fault was never hit")
    sim.discord.heal()
    sim.run_until("2027-01-12 11:00")
    visit(sim, "2027-01-13")
    got = sim.discord.delivered(target, channel=FLIGHT_CHANNEL)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times, expected 1"


@pytest.mark.parametrize(
    "count",
    [
        pytest.param(10, id="control"),
        pytest.param(13, marks=failing(F2), id="thirteen"),
    ],
)
def test_overflowing_flight_digest_shows_every_deal_the_same_morning(sim: Sim, count: int) -> None:
    """F2: every deal counted in the flight digest is shown in that morning's messages."""
    boot_sim(sim)
    deals = [
        flight_deal(1400001 + index, title=f"Lot numer {index}", temperature=300 + index)
        for index in range(count)
    ]
    sim.site.add(*deals)
    visit(sim, "2027-01-12")
    messages = digests(sim)
    expected_messages = 1 if count == 10 else 2
    counts = {deal.id: len(sim.discord.delivered(deal, channel=FLIGHT_CHANNEL)) for deal in deals}
    wrong = {deal_id: count for deal_id, count in counts.items() if count != 1}
    assert (len(messages), wrong) == (expected_messages, {}), (
        f"{len(messages)} flight digest messages were sent for {count} deals, expected "
        f"{expected_messages}, and deals were delivered {wrong} times"
    )


@pytest.mark.parametrize(
    "crash",
    [
        pytest.param(False, id="control"),
        pytest.param(True, marks=failing(F3), id="crash_on_send"),
    ],
)
def test_crash_while_sending_digest_is_not_silent(sim: Sim, crash: bool) -> None:
    """F3: a digest lost in a crash is delivered later or reported with the deal id."""
    boot_sim(sim)
    target = flight_deal()
    sim.site.add(target)
    if crash:
        sim.discord.crash_on_send(accepted=False)
    sim.run_until("2027-01-12 10:30")
    crashed_at = sim.now
    if crash:
        require(not sim.alive, "the process survived the crash on send")
        sim.boot(crashed_at + datetime.timedelta(minutes=2))
        sim.run_until("2027-01-12 10:30")
    visit(sim, "2027-01-13")
    got = sim.discord.delivered(target, channel=FLIGHT_CHANNEL)
    traced = any(
        str(target.id) in record.getMessage() for record in sim.logged("WARNING", since=crashed_at)
    )
    assert len(got) >= 1 or traced, (
        f"deal {target.id} was never delivered after the crash and no warning named it"
    )


@pytest.mark.parametrize(
    "day",
    [
        pytest.param("2027-01-12", marks=failing(F4), id="winter"),
        pytest.param("2027-07-13", marks=failing(F4), id="summer"),
    ],
)
def test_digest_leaves_at_eight_local(sim: Sim, day: str) -> None:
    """F4: the flight digest is sent at 08:00 local time."""
    boot_sim(sim, f"{day} 07:30")
    sim.site.add(flight_deal(published=f"{day} 06:00"))
    sim.run_until(f"{day} 10:30")
    messages = digests(sim)
    require(len(messages) == 1, f"{len(messages)} flight digests were sent on {day}, expected 1")
    at = messages[0].at.astimezone(WARSAW)
    assert at.hour == 8, f"the digest left at {at:%H:%M} instead of 08:00 local"


@pytest.mark.parametrize(
    "source",
    [
        pytest.param("env", id="control"),
        pytest.param("dotenv", marks=failing(F5), id="dotenv_file"),
    ],
)
def test_flight_settings_are_read_from_the_env_file(sim: Sim, source: str) -> None:
    """F5: the flight channel and hour from the .env file take effect."""
    sim.env.pop("FLIGHT_CHANNEL_ID")
    if source == "dotenv":
        (sim.app_dir / ".env").write_text(
            f"FLIGHT_CHANNEL_ID={DEALS_CHANNEL}\nFLIGHT_SCHEDULE_HOUR=17\n", encoding="utf-8"
        )
    else:
        sim.env["FLIGHT_CHANNEL_ID"] = str(DEALS_CHANNEL)
        sim.env["FLIGHT_SCHEDULE_HOUR"] = "17"
    sim.boot("2027-01-12 08:00")
    target = flight_deal()
    sim.site.add(target)
    sim.run_until("2027-01-12 21:00")
    got = [
        message
        for message in sim.discord.delivered(target, channel=DEALS_CHANNEL)
        if message.at.astimezone(WARSAW) >= local("2027-01-12 17:00")
    ]
    assert len(got) == 1, (
        f"deal {target.id} delivered {len(got)} times to channel {DEALS_CHANNEL} "
        "at 17:00 or later, expected 1"
    )


@pytest.mark.parametrize(
    "case",
    [
        pytest.param("control", id="control"),
        pytest.param("site_403", marks=failing(F6), id="site_403"),
        pytest.param("down", marks=failing(F6), id="down"),
        pytest.param("channel_unavailable", marks=failing(F6), id="channel_unavailable"),
    ],
)
def test_failed_morning_is_made_up_same_day(sim: Sim, case: str) -> None:
    """F6: a flight morning lost to an outage is still delivered that day."""
    sim.env["FLIGHT_CHANNEL_ID"] = str(FLIGHT_CHANNEL)
    sim.boot("2027-01-11 07:20")
    first = flight_deal(1400001, published="2027-01-11 06:00")
    sim.site.add(first)
    sim.run_until("2027-01-11 10:30")
    require(
        len(sim.discord.delivered(first, channel=FLIGHT_CHANNEL)) == 1,
        "the deal was not delivered on the successful morning",
    )
    target = flight_deal(1400002, title="Lot do Paryza", published="2027-01-12 06:00")
    sim.site.add(target)
    if case == "channel_unavailable":
        sim.discord.guild_available = False
        sim.discord.fail("fetch_channel", 503)
        sim.discord.fail("send", 503, channel=FLIGHT_CHANNEL)
    if case == "site_403":
        sim.site.fail(403)
    sim.kill()
    if case == "down":
        sim.boot("2027-01-12 10:40")
    else:
        sim.boot("2027-01-12 07:20")
        sim.run_until("2027-01-12 10:40")
        if case == "site_403":
            require(
                any(request.status == 403 for request in sim.site.requests),
                "the site outage was never hit",
            )
        sim.site.heal()
        sim.discord.heal()
        if case == "channel_unavailable":
            sim.discord.restore_guild()
    sim.run_until("2027-01-12 23:00")
    got = sim.discord.delivered(target, channel=FLIGHT_CHANNEL)
    assert len(got) == 1, (
        f"deal {target.id} delivered {len(got)} times on the failed flight morning, expected 1"
    )


@pytest.mark.parametrize(
    "hot_count",
    [
        pytest.param(19, id="control"),
        pytest.param(20, marks=failing(F7), id="twenty_hot"),
    ],
)
def test_cooler_flight_deal_is_delivered(sim: Sim, hot_count: int) -> None:
    """F7: a flight deal below the hottest twenty of the page is still delivered."""
    boot_sim(sim)
    hot = [
        flight_deal(
            1400001 + index,
            title=f"Goracy lot {index}",
            published="2027-01-11 06:00",
            temperature=500 + index,
        )
        for index in range(hot_count)
    ]
    target = flight_deal(
        1400100, title="Chlodny lot", published="2027-01-13 06:00", temperature=300
    )
    sim.site.add(*hot, target)
    for day in ("2027-01-12", "2027-01-13", "2027-01-14"):
        visit(sim, day)
    got = sim.discord.delivered(target, channel=FLIGHT_CHANNEL)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times, expected 1"


@pytest.mark.parametrize(
    "later",
    [
        pytest.param("2027-02-05", id="control"),
        pytest.param("2027-02-13", marks=failing(F8), id="after_cleanup"),
    ],
)
def test_delivered_flight_deal_is_not_sent_again(sim: Sim, later: str) -> None:
    """F8: a flight deal already delivered is not sent again a month later."""
    boot_sim(sim)
    target = flight_deal()
    sim.site.add(target)
    visit(sim, "2027-01-12")
    require(
        len(sim.discord.delivered(target, channel=FLIGHT_CHANNEL)) == 1,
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
    got = sim.discord.delivered(target, channel=FLIGHT_CHANNEL)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times, expected 1"
