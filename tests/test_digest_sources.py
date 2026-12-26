from __future__ import annotations

import datetime
import re

import pytest
from support.clock import WARSAW, local
from support.marks import failing
from support.pepper import Deal, group_page
from support.sim import Sim, require
from support.steps import add_schedule, newcomers, says_blocked_since, words_option

SLUG = "podzespoly-komputerowe"
MONITORS = "monitory"
CHANNEL = 1001
OTHER_CHANNEL = 1002
FLIGHT_CHANNEL = 1002
DAY_ONE = "2027-01-12"
DAY_TWO = "2027-01-13"
OLD_ID = 1400000
WORDS_REASON = "design: a digest has no words yet"
CAP_REASON = "design: a price cap lets unpriced deals through"
C5_REASON = "C5: a missed run is not made up"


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


@failing(WORDS_REASON)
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
    sim.site.fail(403, "/grupa")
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


@failing(WORDS_REASON)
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
    sim.site.fail(403, "/grupa")
    sim.run_until(f"{DAY_ONE} 09:10")
    got = counts_in(sim, deals)
    expected = {1400101: 1, 1400102: 1, 1400103: 0, 1400104: 0}
    assert got == expected, (
        f"deliveries to channel {CHANNEL} by 09:10 with group pages blocked were {got}, "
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
        pytest.param("category", marks=failing(WORDS_REASON), id="category"),
        pytest.param("flight", marks=failing(WORDS_REASON), id="flight"),
    ],
)
def test_blocked_digest_uses_the_starting_words(sim: Sim, path: str) -> None:
    if path == "category":
        boot(sim)
        add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
        deals = [
            Deal(
                1400101,
                "Procesor Ryzen 7",
                published=f"{DAY_ONE} 08:20",
                groups=(),
                category="Elektronika",
            )
        ]
        channel = CHANNEL
        expected = {1400101: 1}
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
    sim.site.fail(403, "/grupa")
    sim.run_until(until)
    got = counts_in(sim, deals, channel)
    assert got == expected, (
        f"digest deliveries in channel {channel} on the {path} path by {until} with group "
        f"pages blocked were {got}, expected {expected}; messages at "
        f"{digest_times(sim, channel)}"
    )


@failing(WORDS_REASON)
def test_words_add_deals_while_the_page_works(sim: Sim) -> None:
    boot(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}> {words_option('zasilacz')}")
    feed_only = Deal(
        1400101,
        "Zasilacz 750W",
        published=f"{DAY_ONE} 08:20",
        groups=(),
        category="Elektronika",
    )
    page_only = Deal(
        1400102,
        "Monitor Dell",
        published=f"{DAY_ONE} 08:20",
        groups=(SLUG,),
        feed_from="2027-02-01 00:00",
    )
    both = Deal(1400103, "Zasilacz 600W", published=f"{DAY_ONE} 08:20", groups=(SLUG,))
    sim.site.add(feed_only, page_only, both)
    sim.run_until(f"{DAY_ONE} 09:10")
    got = counts_in(sim, [feed_only, page_only, both])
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


def test_digest_goes_out_from_the_page_when_the_feed_is_blocked(sim: Sim) -> None:
    boot(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    target = Deal(1400101, "Monitor Dell", published=f"{DAY_ONE} 08:20", groups=(SLUG,))
    sim.site.add(target)
    sim.run_until(f"{DAY_ONE} 08:50")
    sim.site.fail(403, "/rss")
    sim.run_until(f"{DAY_ONE} 09:10")
    got = sim.discord.delivered(target, channel=CHANNEL)
    assert len(got) == 1, (
        f"page deal {target.id} delivered {len(got)} times to channel {CHANNEL} by 09:10 with "
        f"the feed blocked; digest messages at {digest_times(sim)}"
    )


@pytest.mark.parametrize(
    ("path", "blocked"),
    [
        pytest.param("category", False, id="pages_work"),
        pytest.param("category", True, marks=failing(WORDS_REASON), id="pages_blocked"),
        pytest.param("flight", True, marks=failing(WORDS_REASON), id="flight_pages_blocked"),
    ],
)
def test_digest_says_that_the_pages_are_blocked(sim: Sim, path: str, blocked: bool) -> None:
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
        sim.site.fail(403, "/grupa")
    sim.run_until(until)
    state = "blocked" if blocked else "working"
    messages = sim.discord.sent(channel=channel)
    assert messages, (
        f"{len(messages)} messages in channel {channel} by {until} with pages {state}, "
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
        f"digest text says 'blocked since': {said} with pages {state}, expected {blocked}; "
        f"messages at {digest_times(sim, channel)}; texts {text!r}"
    )


@failing(WORDS_REASON)
def test_minimum_temperature_needs_a_known_temperature(sim: Sim) -> None:
    boot(sim, groups=(SLUG, MONITORS), flight_channel=CHANNEL)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}> min:100 {words_option('zasilacz')}")
    add_schedule(sim, f"{MONITORS} daily 09:00 <#{OTHER_CHANNEL}> {words_option('zasilacz')}")
    target = Deal(
        1400101,
        "Zasilacz 750W",
        temperature=150,
        published=f"{DAY_ONE} 08:20",
        groups=(SLUG,),
    )
    sim.site.add(target)
    sim.run_until(f"{DAY_ONE} 08:50")
    sim.site.fail(403, "/grupa")
    sim.run_until(f"{DAY_ONE} 09:10")
    first = {
        CHANNEL: len(sim.discord.delivered(target, channel=CHANNEL)),
        OTHER_CHANNEL: len(sim.discord.delivered(target, channel=OTHER_CHANNEL)),
    }
    assert first == {CHANNEL: 0, OTHER_CHANNEL: 1}, (
        f"deal {target.id} delivered {first} on the blocked day, expected "
        f"{{{CHANNEL}: 0, {OTHER_CHANNEL}: 1}}; messages at {digest_times(sim, CHANNEL)} and "
        f"{digest_times(sim, OTHER_CHANNEL)}"
    )
    sim.site.heal()
    sim.run_until(f"{DAY_TWO} 09:10")
    second = {
        CHANNEL: len(sim.discord.delivered(target, channel=CHANNEL)),
        OTHER_CHANNEL: len(sim.discord.delivered(target, channel=OTHER_CHANNEL)),
    }
    assert second == {CHANNEL: 1, OTHER_CHANNEL: 1}, (
        f"deal {target.id} delivered {second} on the next day, expected "
        f"{{{CHANNEL}: 1, {OTHER_CHANNEL}: 1}}; messages at {digest_times(sim, CHANNEL)} and "
        f"{digest_times(sim, OTHER_CHANNEL)}"
    )


@failing(CAP_REASON)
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


def test_saved_group_page_is_read(sim: Sim) -> None:
    boot(sim)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    sim.site.replace(group_page(), f"/grupa/{SLUG}")
    sim.run_until(f"{DAY_ONE} 09:10")
    deal_ids = [1410864, 1418504, 1405019, 1404472]
    got = {deal_id: len(sim.discord.delivered(deal_id, channel=CHANNEL)) for deal_id in deal_ids}
    expected = dict.fromkeys(deal_ids, 1)
    assert got == expected, (
        f"saved group page deals delivered {got} times to channel {CHANNEL}, expected "
        f"{expected}; digest messages at {digest_times(sim)}"
    )


@pytest.mark.parametrize(
    ("schedule", "down_until", "next_run"),
    [
        pytest.param(
            "daily 09:00",
            f"{DAY_ONE} 20:00",
            DAY_TWO,
            marks=failing(C5_REASON),
            id="daily",
        ),
        pytest.param(
            "weekly 09:00 tuesday",
            "2027-01-14 15:00",
            "2027-01-19",
            marks=failing(C5_REASON),
            id="weekly",
        ),
        pytest.param(
            "monthly 09:00 12",
            "2027-01-22 15:00",
            "2027-02-12",
            marks=failing(C5_REASON),
            id="monthly",
        ),
        pytest.param(
            "daily 09:00",
            "2027-01-15 20:00",
            "2027-01-16",
            marks=failing(C5_REASON),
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
