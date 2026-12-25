from __future__ import annotations

import datetime
from typing import Any

import pytest
from support.clock import local
from support.pepper import Deal
from support.sim import Sim, require

PUBLISHED = "2027-01-12 08:20"
LONG_PHRASE = ("ryzen " * 42).strip()


def failing(reason: str) -> Any:
    return pytest.mark.xfail(strict=True, raises=AssertionError, reason=reason)


def make_deal(
    deal_id: int = 1400001,
    *,
    title: str = "Procesor Ryzen 7",
    published: str = PUBLISHED,
    temperature: float = 120,
    price: float | int | None = 99.99,
    expired: bool = False,
) -> Deal:
    return Deal(
        id=deal_id,
        title=title,
        temperature=temperature,
        price=price,
        published=published,
        expired=expired,
    )


def try_watch(sim: Sim, query: str, *, user: int = 2) -> bool:
    mark = len(sim.discord.messages)
    sim.say(user, f"p watch:{query}")
    return any(
        "Watching" in message.text
        for message in sim.discord.messages[mark:]
        if message.kind == "reply"
    )


def watch(sim: Sim, query: str = "ryzen", *, user: int = 2) -> None:
    require(try_watch(sim, query, user=user), f"user {user} was not told the bot watches {query!r}")


def elapsed(moment: datetime.datetime, other: datetime.datetime) -> datetime.timedelta:
    utc = datetime.timezone.utc
    return moment.astimezone(utc) - other.astimezone(utc)


def test_hot_deal_delivered_once(sim: Sim) -> None:
    sim.boot("2027-01-12 08:00")
    watch(sim)
    target = make_deal()
    sim.site.add(target)
    sim.run_until("2027-01-12 10:00")
    got = sim.discord.delivered(target, user=2)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times, expected 1"
    delay = elapsed(got[0].at, local(PUBLISHED))
    assert delay <= datetime.timedelta(minutes=16), f"deal {target.id} took {delay} to arrive"


def test_deal_without_watched_word_is_not_sent(sim: Sim) -> None:
    sim.boot("2027-01-12 08:00")
    watch(sim)
    other = make_deal(title="Laptop Lenovo")
    sim.site.add(other)
    sim.run_until("2027-01-12 10:00")
    assert sim.discord.delivered(other, user=2) == [], f"deal {other.id} was delivered"


def test_expired_deal_is_not_sent(sim: Sim) -> None:
    sim.boot("2027-01-12 08:00")
    watch(sim)
    target = make_deal(expired=True)
    sim.site.add(target)
    sim.run_until("2027-01-12 10:00")
    assert sim.discord.delivered(target, user=2) == [], f"expired deal {target.id} was delivered"


def test_price_cap_filters_deals(sim: Sim) -> None:
    sim.boot("2027-01-12 08:00")
    watch(sim, "ryzen < 100")
    too_expensive = make_deal(1400001, price=150)
    cheap = make_deal(1400002, price=90)
    sim.site.add(too_expensive, cheap)
    sim.run_until("2027-01-12 10:00")
    require(
        not sim.discord.delivered(too_expensive, user=2),
        f"deal {too_expensive.id} over the cap was delivered",
    )
    got = sim.discord.delivered(cheap, user=2)
    assert len(got) == 1, f"deal {cheap.id} delivered {len(got)} times, expected 1"


def test_warming_deal_waits_for_temperature(sim: Sim) -> None:
    sim.boot("2027-01-12 08:00")
    watch(sim)
    target = make_deal(temperature=10)
    sim.site.add(target)
    sim.run_until("2027-01-12 11:00")
    require(not sim.discord.delivered(target, user=2), "cold deal was delivered before warming")
    target.temperature = 60
    sim.run_until("2027-01-12 12:00")
    got = sim.discord.delivered(target, user=2)
    assert len(got) == 1, f"warmed deal {target.id} delivered {len(got)} times, expected 1"
    delay = elapsed(got[0].at, local("2027-01-12 11:00"))
    assert datetime.timedelta(0) < delay < datetime.timedelta(minutes=16), (
        f"warmed deal came {delay}"
    )


def test_failed_cycle_is_caught_up(sim: Sim) -> None:
    sim.boot("2027-01-12 08:00")
    watch(sim)
    target = make_deal()
    sim.site.add(target)
    sim.run_until("2027-01-12 08:10")
    sim.site.fail(403)
    sim.run_until("2027-01-12 08:40")
    sim.site.heal()
    sim.run_until("2027-01-12 09:00")
    got = sim.discord.delivered(target, user=2)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times, expected 1"


def test_restart_does_not_repeat_delivery(sim: Sim) -> None:
    sim.boot("2027-01-12 08:00")
    watch(sim)
    target = make_deal()
    sim.site.add(target)
    sim.run_until("2027-01-12 08:40")
    require(
        len(sim.discord.delivered(target, user=2)) == 1, "deal was not delivered before restart"
    )
    sim.kill()
    sim.boot("2027-01-12 08:50")
    sim.run_until("2027-01-12 10:00")
    got = sim.discord.delivered(target, user=2)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times after restart, expected 1"


def test_closed_dm_does_not_stop_other_user(sim: Sim) -> None:
    sim.boot("2027-01-12 08:00")
    watch(sim, user=2)
    watch(sim, user=3)
    sim.discord.fail("send", 403, 50007, "Cannot send messages to this user", user=3)
    target = make_deal()
    sim.site.add(target)
    sim.run_until("2027-01-12 10:00")
    require(not sim.discord.delivered(target, user=3), "user 3 had a closed DM yet was delivered")
    got = sim.discord.delivered(target, user=2)
    assert len(got) == 1, f"deal {target.id} delivered to user 2 {len(got)} times, expected 1"


@pytest.mark.parametrize(
    ("day", "published"),
    [
        pytest.param("2027-03-28", "2027-03-28 01:50", id="spring_forward"),
        pytest.param("2027-10-31", "2027-10-31 02:20", id="fall_back"),
    ],
)
def test_clock_change_delivery_is_timely(sim: Sim, day: str, published: str) -> None:
    sim.boot(f"{day} 00:30")
    watch(sim)
    target = make_deal(published=published)
    sim.site.add(target)
    sim.run_until(f"{day} 06:00")
    got = sim.discord.delivered(target, user=2)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times, expected 1"
    delay = elapsed(got[0].at, local(published))
    assert delay <= datetime.timedelta(minutes=16), f"deal {target.id} took {delay}"


A1_REASON = "A1: marked as seen before Discord accepts the message"


@pytest.mark.parametrize(
    "fault",
    [
        pytest.param(None, id="control"),
        pytest.param(
            ("send", 403, 50007, "Cannot send messages to this user"),
            marks=failing(A1_REASON),
            id="closed_dm",
        ),
        pytest.param(("send", 500, 0, ""), marks=failing(A1_REASON), id="send_500"),
        pytest.param(("fetch_user", 500, 0, ""), marks=failing(A1_REASON), id="user_lookup_500"),
    ],
)
def test_failed_delivery_is_retried(sim: Sim, fault: tuple[str, int, int, str] | None) -> None:
    """A1: a deal is still delivered after the first attempt fails."""
    sim.boot("2027-01-12 08:00")
    watch(sim)
    sim.run_until("2027-01-12 08:10")
    target = make_deal()
    sim.site.add(target)
    sim.run_until("2027-01-12 08:12")
    if fault is not None:
        sim.discord.fail(*fault)
    sim.run_until("2027-01-12 08:50")
    sim.discord.heal()
    if fault is not None:
        kind, status, _, _ = fault
        if kind == "send":
            require(
                any(entry["status"] == status for entry in sim.discord.refused),
                f"no message was refused with status {status}",
            )
        else:
            require(
                any(
                    "Could not fetch user" in record.getMessage()
                    for record in sim.logged("WARNING")
                ),
                "the user lookup failure was not logged",
            )
    sim.run_until("2027-01-12 12:00")
    got = sim.discord.delivered(target, user=2)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times, expected 1"


@pytest.mark.parametrize(
    "crash",
    [
        pytest.param(False, id="control"),
        pytest.param(
            True,
            marks=failing("A2: crash while sending loses the messages not yet attempted"),
            id="crash",
        ),
    ],
)
def test_crash_does_not_lose_pending_dms(sim: Sim, crash: bool) -> None:
    """A2: every watcher gets the deal even when the process dies while sending."""
    sim.boot("2027-01-12 08:00")
    watch(sim, user=2)
    watch(sim, user=3)
    sim.run_until("2027-01-12 08:10")
    target = make_deal()
    sim.site.add(target)
    if crash:
        sim.discord.crash_on_send(accepted=True)
    sim.run_until("2027-01-12 08:40")
    if crash:
        require(not sim.alive, "the process survived the crash on send")
        sim.boot(sim.now + datetime.timedelta(minutes=2))
    sim.run_until("2027-01-12 12:00")
    missing = [user for user in (2, 3) if not sim.discord.delivered(target, user=user)]
    assert not missing, f"deal {target.id} never reached users {missing}"


@pytest.mark.parametrize(
    "count",
    [
        pytest.param(4, id="control"),
        pytest.param(
            5,
            marks=failing("A3: only the first five search results are read"),
            id="overtaken",
        ),
    ],
)
def test_overtaken_deal_is_delivered(sim: Sim, count: int) -> None:
    """A3: a deal pushed out of the first five results is still delivered."""
    sim.boot("2027-01-12 08:00")
    watch(sim)
    target = make_deal(temperature=10)
    sim.site.add(target)
    sim.run_until("2027-01-12 09:00")
    newer = [
        make_deal(1400001 + index, published="2027-01-12 09:00", temperature=5)
        for index in range(1, count + 1)
    ]
    sim.site.add(*newer)
    sim.run_until("2027-01-12 10:00")
    target.temperature = 120
    sim.run_until("2027-01-12 12:00")
    got = sim.discord.delivered(target, user=2)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times, expected 1"


@pytest.mark.parametrize(
    "count",
    [
        pytest.param(5, id="control"),
        pytest.param(
            7,
            marks=failing("A3: only the first five search results are read"),
            id="burst",
        ),
    ],
)
def test_burst_of_deals_is_delivered(sim: Sim, count: int) -> None:
    """A3: every deal in a burst of matching deals is delivered."""
    sim.boot("2027-01-12 08:00")
    watch(sim)
    deals = [
        make_deal(1400001 + index, published=f"2027-01-12 08:{16 + index:02d}")
        for index in range(count)
    ]
    sim.site.add(*deals)
    sim.run_until("2027-01-12 12:00")
    missing = [deal.id for deal in deals if not sim.discord.delivered(deal, user=2)]
    assert not missing, f"deals {missing} were never delivered"


@pytest.mark.parametrize(
    ("published", "expected"),
    [
        pytest.param("2027-01-12 07:00", 1, id="control"),
        pytest.param(
            "2027-01-07 08:00",
            0,
            marks=failing("A4: age is never checked, because publishedAt is now a number"),
            id="five_days_old",
        ),
    ],
)
def test_stale_deal_is_not_delivered(sim: Sim, published: str, expected: int) -> None:
    """A4: a deal older than the freshness window is not delivered."""
    sim.boot("2027-01-12 08:00")
    target = make_deal(published=published, temperature=500)
    sim.site.add(target)
    watch(sim)
    sim.run_until("2027-01-12 09:00")
    got = sim.discord.delivered(target, user=2)
    assert len(got) == expected, (
        f"deal {target.id} published {published} delivered {len(got)} times, expected {expected}"
    )


@pytest.mark.parametrize(
    ("price", "expected"),
    [
        pytest.param(5, 1, id="control"),
        pytest.param(0, 1, marks=failing("A5: a free deal is dropped"), id="free"),
    ],
)
def test_free_deal_is_delivered(sim: Sim, price: float | int, expected: int) -> None:
    """A5: a deal priced at zero is delivered."""
    sim.boot("2027-01-12 08:00")
    watch(sim)
    target = make_deal(price=price)
    sim.site.add(target)
    sim.run_until("2027-01-12 09:00")
    got = sim.discord.delivered(target, user=2)
    assert len(got) == expected, (
        f"deal {target.id} priced {price} delivered {len(got)} times, expected {expected}"
    )


@pytest.mark.parametrize(
    ("price", "expected"),
    [
        pytest.param(5, 1, id="control"),
        pytest.param(
            None,
            1,
            marks=failing(
                "A6: a deal without a price is dropped, although the alert list says Any price"
            ),
            id="no_price",
        ),
    ],
)
def test_deal_without_price_is_delivered(
    sim: Sim, price: float | int | None, expected: int
) -> None:
    """A6: an alert without a price cap accepts a deal with no price."""
    sim.boot("2027-01-12 08:00")
    watch(sim)
    sim.say(2, "p alerts")
    require(
        any(
            "Any price" in message.text
            for message in sim.discord.messages
            if message.kind == "reply"
        ),
        "the alert list did not say Any price",
    )
    target = make_deal(price=price)
    sim.site.add(target)
    sim.run_until("2027-01-12 09:00")
    got = sim.discord.delivered(target, user=2)
    assert len(got) == expected, (
        f"deal {target.id} with price {price} delivered {len(got)} times, expected {expected}"
    )


@pytest.mark.parametrize(
    "phrase",
    [
        pytest.param("ryzen", id="control"),
        pytest.param(
            LONG_PHRASE,
            marks=failing("A7: a long phrase makes the message title longer than Discord allows"),
            id="long_phrase",
        ),
    ],
)
def test_long_phrase_is_refused_or_delivered(sim: Sim, phrase: str) -> None:
    """A7: a long watch phrase is either refused when added or still delivers."""
    sim.boot("2027-01-12 08:00")
    accepted = try_watch(sim, phrase)
    target = make_deal()
    sim.site.add(target)
    sim.run_until("2027-01-12 09:00")
    got = sim.discord.delivered(target, user=2)
    if accepted and not got:
        require(
            any(entry["code"] == 50035 for entry in sim.discord.refused),
            "Discord refused no message with code 50035",
        )
    assert not accepted or len(got) == 1, (
        f"the watch was accepted but deal {target.id} delivered {len(got)} times, expected 1"
    )
