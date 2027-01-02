from __future__ import annotations

import datetime
import re

import pytest
from support.clock import WARSAW, local
from support.pepper import Deal
from support.sim import Sim, require
from support.steps import add_schedule, newcomers, says_blocked_since, words_option

SLUG = "podzespoly-komputerowe"
MONITORS = "monitory"
FLIGHTS = "bilety-lotnicze"
CHANNEL = 1001
FLIGHT_CHANNEL = 1002
DAY_ONE = "2027-01-12"
DAY_TWO = "2027-01-13"
OLD_ID = 1400000


def boot(
    sim: Sim,
    when: str = f"{DAY_ONE} 08:30",
    *,
    groups: tuple[str, ...] = (SLUG,),
    flight_channel: int = FLIGHT_CHANNEL,
) -> None:
    sim.env["FLIGHT_CHANNEL_ID"] = str(flight_channel)
    sim.boot(when)
    old_published = (local(when) - datetime.timedelta(days=10)).strftime("%Y-%m-%d %H:%M")
    for index, slug in enumerate(groups):
        sim.site.add(
            Deal(
                OLD_ID + index,
                "Stary fotel",
                published=old_published,
                temperature=900,
                groups=(slug,),
                category="Dom i mieszkanie",
            )
        )


def digest_times(sim: Sim, channel: int = CHANNEL) -> list[str]:
    return [
        message.at.astimezone(WARSAW).strftime("%m-%d %H:%M:%S")
        for message in sim.discord.sent(channel=channel)
    ]


def counts_in(sim: Sim, deals: list[Deal], channel: int = CHANNEL) -> dict[int, int]:
    return {deal.id: len(sim.discord.delivered(deal, channel=channel)) for deal in deals}


def test_weekly_words_reach_back_over_the_week_and_a_restart(sim: Sim) -> None:
    boot(sim, f"{DAY_ONE} 09:30")
    add_schedule(sim, f"{SLUG} weekly 09:00 <#{CHANNEL}> tuesday {words_option('zasilacz')}")
    deal = Deal(
        1400101,
        "Zasilacz 750W",
        published="2027-01-14 10:00",
        groups=(),
        category="Elektronika",
    )
    sim.site.add(deal)
    sim.run_until("2027-01-14 10:40")
    sim.site.add(*newcomers(30, "2027-01-14 11:00"))
    sim.site.fail(403, "/rss/grupa")
    sim.run_until("2027-01-14 12:00")
    sim.kill()
    sim.boot("2027-01-14 12:01")
    sim.run_until("2027-01-14 12:20")
    sim.skip_to("2027-01-19 08:30")
    sim.run_until("2027-01-19 09:10")
    got = sim.discord.delivered(deal, channel=CHANNEL)
    assert len(got) == 1, (
        f"deal {deal.id} delivered {len(got)} times to channel {CHANNEL} by 2027-01-19 09:10, "
        f"expected 1; digest messages at {digest_times(sim)}"
    )


def test_blocked_digest_is_filled_by_its_own_words(sim: Sim) -> None:
    boot(sim)
    add_schedule(
        sim, f"{SLUG} daily 09:00 <#{CHANNEL}> {words_option('zasilacz', 'karta graficzna')}"
    )
    deals = [
        Deal(
            1400101,
            "Zasilacz 750W",
            published=f"{DAY_ONE} 08:20",
            groups=(),
            category="Elektronika",
        ),
        Deal(
            1400102,
            "Karta RTX 5070 graficzna",
            published=f"{DAY_ONE} 08:20",
            groups=(),
            category="Elektronika",
        ),
        Deal(
            1400103,
            "Procesor Ryzen 7",
            published=f"{DAY_ONE} 08:20",
            groups=(),
            category="Elektronika",
        ),
        Deal(
            1400104,
            "Karta podarunkowa",
            published=f"{DAY_ONE} 08:20",
            groups=(),
            category="Elektronika",
        ),
    ]
    sim.site.add(*deals)
    sim.run_until(f"{DAY_ONE} 08:50")
    sim.site.fail(403, "/rss/grupa")
    sim.run_until(f"{DAY_ONE} 09:10")
    got = counts_in(sim, deals)
    expected = {1400101: 1, 1400102: 1, 1400103: 0, 1400104: 0}
    assert got == expected, (
        f"deliveries to channel {CHANNEL} by 09:10 with group feeds blocked were {got}, "
        f"expected {expected}; digest messages at {digest_times(sim)}"
    )
    text = "\n".join(message.text for message in sim.discord.sent(channel=CHANNEL))
    assert not re.search(r"(?<!\d)0\s*°", text), (
        f"digest text shows unknown temperature as zero: {text!r}"
    )
    assert "None" not in text, f"digest text shows None: {text!r}"


@pytest.mark.parametrize(
    "path",
    [
        pytest.param("category", id="category"),
        pytest.param("flight", id="flight"),
    ],
)
def test_blocked_digest_uses_the_starting_words(sim: Sim, path: str) -> None:
    if path == "category":
        boot(sim, groups=(FLIGHTS,))
        add_schedule(sim, f"{FLIGHTS} daily 09:00 <#{CHANNEL}>")
        deals = [
            Deal(1400101, "Lot do Rzymu", category="Podróże", groups=()),
            Deal(1400102, "Lotniczy fotel do symulatora", category="Gaming", groups=()),
        ]
        channel = CHANNEL
        expected = {1400101: 1, 1400102: 0}
        blocked_at = f"{DAY_ONE} 08:50"
        until = f"{DAY_ONE} 09:10"
    else:
        boot(sim, f"{DAY_ONE} 07:30", groups=())
        deals = [
            Deal(1400101, "Lot do Rzymu", category="Podróże", groups=()),
            Deal(1400102, "Lotniczy fotel do symulatora", category="Gaming", groups=()),
        ]
        channel = FLIGHT_CHANNEL
        expected = {1400101: 1, 1400102: 0}
        blocked_at = f"{DAY_ONE} 07:50"
        until = f"{DAY_ONE} 10:30"
    sim.site.add(*deals)
    sim.run_until(blocked_at)
    sim.site.fail(403, "/rss/grupa")
    sim.run_until(until)
    got = counts_in(sim, deals, channel)
    assert got == expected, (
        f"digest deliveries in channel {channel} on the {path} path by {until} with group "
        f"feeds blocked were {got}, expected {expected}; messages at "
        f"{digest_times(sim, channel)}"
    )


def test_words_add_deals_while_the_group_feed_works(sim: Sim) -> None:
    boot(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}> {words_option('zasilacz')}")
    feed_only = Deal(
        1400101,
        "Zasilacz 750W",
        published=f"{DAY_ONE} 08:20",
        groups=(),
        category="Elektronika",
    )
    group_only = Deal(
        1400102,
        "Monitor Dell",
        published=f"{DAY_ONE} 08:20",
        groups=(SLUG,),
        feed_from="2027-02-01 00:00",
    )
    both = Deal(1400103, "Zasilacz 600W", published=f"{DAY_ONE} 08:20", groups=(SLUG,))
    sim.site.add(feed_only, group_only, both)
    sim.run_until(f"{DAY_ONE} 09:10")
    got = counts_in(sim, [feed_only, group_only, both])
    expected = {1400101: 1, 1400102: 1, 1400103: 1}
    assert got == expected, (
        f"deliveries to channel {CHANNEL} by 09:10 were {got}, expected {expected}; "
        f"digest messages at {digest_times(sim)}"
    )
    links = [
        message.text.count(f"-{both.id})")
        for message in sim.discord.delivered(both, channel=CHANNEL)
    ]
    assert links == [1], (
        f"deal {both.id} appears in -{both.id}) links {links} times across its messages, "
        f"expected [1]"
    )


def test_digest_goes_out_from_the_group_feed_when_the_feed_is_blocked(sim: Sim) -> None:
    boot(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    target = Deal(1400101, "Monitor Dell", published=f"{DAY_ONE} 08:20", groups=(SLUG,))
    sim.site.add(target)
    sim.run_until(f"{DAY_ONE} 08:50")
    sim.site.fail(403, "/rss/wszystkie")
    sim.run_until(f"{DAY_ONE} 09:10")
    got = sim.discord.delivered(target, channel=CHANNEL)
    assert len(got) == 1, (
        f"group deal {target.id} delivered {len(got)} times to channel {CHANNEL} by 09:10 with "
        f"the feed blocked; digest messages at {digest_times(sim)}"
    )


@pytest.mark.parametrize(
    ("path", "blocked"),
    [
        pytest.param("category", False, id="feeds_work"),
        pytest.param("category", True, id="feeds_blocked"),
        pytest.param("flight", True, id="flight_feeds_blocked"),
    ],
)
def test_digest_says_that_the_group_feeds_are_blocked(sim: Sim, path: str, blocked: bool) -> None:
    if path == "category":
        boot(sim)
        add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}> {words_option('zasilacz')}")
        target = Deal(
            1400101,
            "Zasilacz 750W",
            published=f"{DAY_ONE} 08:20",
            temperature=300,
            groups=(SLUG,),
        )
        channel = CHANNEL
        blocked_at = f"{DAY_ONE} 08:50"
        until = f"{DAY_ONE} 09:10"
    else:
        boot(sim, f"{DAY_ONE} 07:30", groups=())
        target = Deal(1400101, "Lot do Rzymu", category="Podróże", groups=())
        channel = FLIGHT_CHANNEL
        blocked_at = f"{DAY_ONE} 07:50"
        until = f"{DAY_ONE} 10:30"
    sim.site.add(target)
    if blocked:
        sim.run_until(blocked_at)
        sim.site.fail(403, "/rss/grupa")
    sim.run_until(until)
    state = "blocked" if blocked else "working"
    messages = sim.discord.sent(channel=channel)
    assert messages, (
        f"{len(messages)} messages in channel {channel} by {until} with feeds {state}, "
        "expected at least 1"
    )
    text = "\n".join(message.text for message in messages)
    if blocked:
        refused = [request for request in sim.site.requests if request.status == 403]
        require(refused, "no Pepper request was refused with 403 before the digest")
        moment = refused[0].at
        said = any(says_blocked_since(message.text, moment) for message in messages)
    else:
        said = "blocked since" in text.lower()
    assert said == blocked, (
        f"digest text says 'blocked since': {said} with feeds {state}, expected {blocked}; "
        f"messages at {digest_times(sim, channel)}; texts {text!r}"
    )


def test_digest_price_cap_and_unpriced_deals(sim: Sim) -> None:
    boot(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}> max:100")
    deals = [
        Deal(1400101, "Zasilacz A", price=90, published=f"{DAY_ONE} 08:20", groups=(SLUG,)),
        Deal(1400102, "Zasilacz B", price=150, published=f"{DAY_ONE} 08:20", groups=(SLUG,)),
        Deal(1400103, "Zasilacz C", price=None, published=f"{DAY_ONE} 08:20", groups=(SLUG,)),
        Deal(
            1400104,
            "Zasilacz D za darmo",
            price=None,
            published=f"{DAY_ONE} 08:20",
            groups=(SLUG,),
        ),
    ]
    sim.site.add(*deals)
    sim.run_until(f"{DAY_ONE} 09:10")
    got = counts_in(sim, deals)
    expected = {1400101: 1, 1400102: 0, 1400103: 0, 1400104: 1}
    assert got == expected, (
        f"deliveries to channel {CHANNEL} by 09:10 under a 100 zł cap were {got}, expected "
        f"{expected}; digest messages at {digest_times(sim)}"
    )


@pytest.mark.parametrize(
    ("schedule", "down_until", "next_run"),
    [
        pytest.param(
            "daily 09:00",
            f"{DAY_ONE} 20:00",
            DAY_TWO,
            id="daily",
        ),
        pytest.param(
            "weekly 09:00 tuesday",
            "2027-01-14 15:00",
            "2027-01-19",
            id="weekly",
        ),
        pytest.param(
            "monthly 09:00 12",
            "2027-01-22 15:00",
            "2027-02-12",
            id="monthly",
        ),
        pytest.param(
            "daily 09:00",
            "2027-01-15 20:00",
            "2027-01-16",
            id="daily_three_days",
        ),
    ],
)
def test_missed_run_goes_out_late(sim: Sim, schedule: str, down_until: str, next_run: str) -> None:
    boot(sim, f"{DAY_ONE} 08:00")
    add_schedule(sim, f"{SLUG} {schedule} <#{CHANNEL}>")
    target = Deal(1400101, "Zasilacz 750W", published=f"{DAY_ONE} 08:20", groups=(SLUG,))
    sim.site.add(target)
    sim.run_until(f"{DAY_ONE} 08:50")
    sim.kill()
    sim.boot(down_until)
    sim.run_for(minutes=10)
    messages = sim.discord.sent(channel=CHANNEL)
    got = sim.discord.delivered(target, channel=CHANNEL)
    assert (len(messages), len(got)) == (1, 1), (
        f"after booting at {down_until} the missed {schedule!r} run produced {len(messages)} "
        f"digests at {digest_times(sim)} and showed deal {target.id} {len(got)} times"
    )
    published = sim.now.astimezone(WARSAW).strftime("%Y-%m-%d %H:%M")
    second = Deal(1400102, "Monitor Dell", published=published, groups=(SLUG,))
    sim.site.add(second)
    sim.skip_to(f"{next_run} 08:50")
    sim.run_until(f"{next_run} 09:10")
    day = datetime.date.fromisoformat(next_run)
    on_day = [
        message
        for message in sim.discord.sent(channel=CHANNEL)
        if message.at.astimezone(WARSAW).date() == day
    ]
    assert len(on_day) == 1, (
        f"{len(on_day)} digests on {next_run} at {digest_times(sim)}, expected 1"
    )
    at = on_day[0].at.astimezone(WARSAW)
    assert local(f"{next_run} 09:00") <= at <= local(f"{next_run} 09:05"), (
        f"the next {schedule!r} digest left at {at:%Y-%m-%d %H:%M:%S}, expected 09:00 to 09:05"
    )


def test_deleted_channel_stops_the_digest(sim: Sim) -> None:
    boot(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    target = Deal(1400101, "Zasilacz 750W", published=f"{DAY_ONE} 08:20", groups=(SLUG,))
    sim.site.add(target)
    sim.kill()
    sim.discord.guild_available = False
    sim.discord.fail("fetch_channel", 404, 10003, "Unknown Channel")
    sim.discord.fail("send", 404, 10003, "Unknown Channel")
    sim.boot(f"{DAY_ONE} 08:50")
    sim.run_until(f"{DAY_ONE} 09:10")
    sim.discord.heal()
    sim.discord.restore_guild()
    sim.skip_to(f"{DAY_TWO} 08:50")
    sim.run_until(f"{DAY_TWO} 09:10")
    messages = sim.discord.sent(channel=CHANNEL)
    got = sim.discord.delivered(target, channel=CHANNEL)
    assert (len(messages), len(got)) == (0, 0), (
        f"{len(messages)} digest messages and {len(got)} showings of deal {target.id} reached "
        f"channel {CHANNEL} after its deletion was repaired, expected none"
    )
