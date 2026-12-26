from __future__ import annotations

import datetime
import re

import pytest
from support.clock import local
from support.marks import failing
from support.pepper import Deal
from support.sim import Sim, require
from support.steps import try_watch, watch

PUBLISHED = "2027-01-12 08:20"
LONG_PHRASE = ("ryzen " * 40).strip()


def make_deal(
    deal_id: int = 1400001,
    *,
    title: str = "Procesor Ryzen 7",
    published: str = PUBLISHED,
    temperature: float = 120,
    price: float | int | None = 99.99,
    feed_from: str | None = None,
    description: str = "Opis okazji",
) -> Deal:
    return Deal(
        id=deal_id,
        title=title,
        temperature=temperature,
        price=price,
        published=published,
        feed_from=feed_from,
        description=description,
    )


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


@failing("design: alerts still wait for 50 degrees")
def test_cold_deal_is_sent_without_waiting(sim: Sim) -> None:
    sim.boot("2027-01-12 08:00")
    watch(sim)
    target = make_deal(temperature=10)
    sim.site.add(target)
    sim.run_until("2027-01-12 10:00")
    got = sim.discord.delivered(target, user=2)
    delay = elapsed(got[0].at, local(PUBLISHED)) if got else None
    within = delay is not None and delay <= datetime.timedelta(minutes=16)
    assert (len(got), within) == (1, True), (
        f"cold deal {target.id} delivered {len(got)} times by 10:00, first arrival delay {delay}"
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
    sim.run_until("2027-01-12 09:45")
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


@pytest.mark.parametrize("closed_user", [2, 3])
def test_closed_dm_does_not_stop_other_user(sim: Sim, closed_user: int) -> None:
    other = 3 if closed_user == 2 else 2
    sim.boot("2027-01-12 08:00")
    watch(sim, user=2)
    watch(sim, user=3)
    sim.discord.fail("send", 403, 50007, "Cannot send messages to this user", user=closed_user)
    target = make_deal()
    sim.site.add(target)
    sim.run_until("2027-01-12 10:00")
    require("send" in sim.discord.fault_hits, "the closed DM fault was never hit")
    require(
        not sim.discord.delivered(target, user=closed_user),
        f"user {closed_user} had a closed DM yet was delivered",
    )
    got = sim.discord.delivered(target, user=other)
    assert len(got) == 1, f"deal {target.id} delivered to user {other} {len(got)} times, expected 1"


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
    if fault is not None:
        kind = fault[0]
        require(
            kind in sim.discord.fault_hits or sim.discord.delivered(target, user=2),
            f"no {kind} request hit the planned fault and the deal was not delivered",
        )
    sim.discord.heal()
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
    """A3: a deal that enters the feed late, behind newer ones, is still delivered."""
    sim.boot("2027-01-12 08:00")
    watch(sim)
    target = make_deal(published="2027-01-12 08:02", feed_from="2027-01-12 08:40")
    newer = [
        make_deal(
            1400002 + index,
            published=f"2027-01-12 08:{3 + index:02d}",
            temperature=120,
        )
        for index in range(count)
    ]
    sim.site.add(target, *newer)
    sim.run_until("2027-01-12 10:00")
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
    ("price", "title", "expected"),
    [
        pytest.param(5, "Procesor Ryzen 7", 1, id="control"),
        pytest.param(
            0,
            "Procesor Ryzen 7 za darmo",
            1,
            marks=failing("A5: a free deal is dropped"),
            id="free_za_darmo",
        ),
        pytest.param(
            0,
            "Bezpłatny procesor Ryzen 7",
            1,
            marks=failing("A5: a free deal is dropped"),
            id="free_bezplatny",
        ),
        pytest.param(0, "Procesor Ryzen 7", 0, id="unpriced_zero"),
        pytest.param(None, "Procesor Ryzen 7", 0, id="unpriced_none"),
    ],
)
def test_unpriced_deal_passes_a_cap_only_when_free(
    sim: Sim, price: float | int | None, title: str, expected: int
) -> None:
    """A5: an alert with a price cap takes an unpriced deal only when its title says free."""
    sim.boot("2027-01-12 08:00")
    watch(sim, "ryzen < 100")
    target = make_deal(title=title, price=price)
    sim.site.add(target)
    sim.run_until("2027-01-12 09:00")
    got = sim.discord.delivered(target, user=2)
    assert len(got) == expected, (
        f"deal {target.id} titled {title!r} priced {price} delivered {len(got)} times, "
        f"expected {expected}"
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
    if price is None:
        text = "\n".join(message.text for message in got)
        assert "price not given" in text.lower(), (
            f"delivered text for deal {target.id} without a price lacks 'price not given': {text!r}"
        )
        assert "None" not in text, f"delivered text shows None: {text!r}"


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
    if phrase == "ryzen":
        require(accepted, "the control watch was not accepted")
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


REJECTED_REASON = "design: a rejected match leaves no reason in the log"
PHRASE_REASON = "design: a phrase must begin a title word, whatever the case and Polish letters"


@pytest.mark.parametrize(
    ("phrase", "title", "expected"),
    [
        pytest.param("rzym", "Loty do Rzymu", 1, id="rzym"),
        pytest.param("rzym", "Wakacje na Krzymie", 0, marks=failing(PHRASE_REASON), id="krzymie"),
        pytest.param(
            "SŁUCHAWKI",
            "Sluchawki Sony",
            1,
            marks=failing(PHRASE_REASON),
            id="upper_polish",
        ),
        pytest.param(
            "sluchawki", "Słuchawki Sony", 1, marks=failing(PHRASE_REASON), id="polish_letter"
        ),
        pytest.param("dysk samsung", "Samsung 990 Pro dysk SSD", 1, id="two_words"),
        pytest.param("dysk samsung", "Dysk Crucial", 0, id="one_word_missing"),
        pytest.param("usb-c", "Kabel USB-C 2 m", 1, id="hyphen"),
        pytest.param("claude", "Kod (Claude Pro) na rok", 1, id="after_paren"),
    ],
)
def test_phrase_matching(sim: Sim, phrase: str, title: str, expected: int) -> None:
    sim.boot("2027-01-12 08:00")
    watch(sim, phrase)
    target = make_deal(title=title)
    sim.site.add(target)
    sim.run_until("2027-01-12 09:00")
    got = sim.discord.delivered(target, user=2)
    assert len(got) == expected, (
        f"phrase {phrase!r} on title {title!r} delivered {len(got)} times, expected {expected}"
    )


def test_phrase_only_in_the_description_does_not_match(sim: Sim) -> None:
    sim.boot("2027-01-12 08:00")
    watch(sim, "ryzen")
    target = make_deal(title="Kask rowerowy", description="Pasuje do Ryzen")
    sim.site.add(target)
    sim.run_until("2027-01-12 09:00")
    got = sim.discord.delivered(target, user=2)
    assert not got, f"deal {target.id} matched a phrase from its description {len(got)} times"


@failing("design: alerts still wait for 50 degrees")
def test_unknown_temperature_is_not_shown_as_zero(sim: Sim) -> None:
    sim.boot("2027-01-12 08:00")
    watch(sim)
    target = make_deal(temperature=0)
    sim.site.add(target)
    sim.run_until("2027-01-12 09:00")
    got = sim.discord.delivered(target, user=2)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times by 09:00, expected 1"
    text = got[0].text
    assert not re.search(r"(?<!\d)0\s*°", text), (
        f"delivered text shows unknown temperature as zero: {text!r}"
    )
    assert "None" not in text, f"delivered text shows None: {text!r}"


@pytest.mark.parametrize(
    ("case", "phrase", "price", "published", "pattern"),
    [
        pytest.param(
            "over_cap",
            "ryzen < 100",
            150,
            "2027-01-12 08:20",
            r"\b(price|cap)\b",
            marks=failing(REJECTED_REASON),
            id="over_cap",
        ),
        pytest.param(
            "unpriced",
            "ryzen < 100",
            None,
            "2027-01-12 08:20",
            r"\b(price|cap)\b",
            marks=failing(REJECTED_REASON),
            id="unpriced",
        ),
        pytest.param(
            "too_old",
            "ryzen",
            99.99,
            "2027-01-10 02:00",
            r"\b(age|old|older|hours?)\b",
            marks=failing("A4: a deal older than a day is delivered"),
            id="too_old",
        ),
    ],
)
def test_rejected_match_leaves_a_reason(
    sim: Sim,
    case: str,
    phrase: str,
    price: float | int | None,
    published: str,
    pattern: str,
) -> None:
    sim.boot("2027-01-12 08:00")
    watch(sim, phrase)
    target = make_deal(price=price, published=published)
    sim.site.add(target)
    sim.run_until("2027-01-12 08:40")
    got = sim.discord.delivered(target, user=2)
    if case == "too_old":
        assert not got, f"deal {target.id} delivered {len(got)} times, expected 0"
    else:
        require(not got, f"deal {target.id} was delivered {len(got)} times despite rejection")
    messages = [record.getMessage() for record in sim.logged("INFO")]
    matched = [message for message in messages if str(target.id) in message]
    assert matched, f"{len(messages)} INFO records since boot, none contains deal id {target.id}"
    named = [message for message in matched if re.search(pattern, message, re.I)]
    assert named, (
        f"{len(matched)} INFO records name deal {target.id}, none names the cause "
        f"{pattern!r}: {[message[:120] for message in matched[:3]]}"
    )


def test_deal_turned_into_a_voucher_is_not_sent_again(sim: Sim) -> None:
    sim.boot("2027-01-12 08:00")
    watch(sim)
    target = make_deal()
    sim.site.add(target)
    sim.run_until("2027-01-12 09:00")
    require(
        len(sim.discord.delivered(target, user=2)) == 1,
        "deal was not delivered before becoming a voucher",
    )
    target.voucher = True
    sim.run_until("2027-01-12 11:00")
    got = sim.discord.delivered(target, user=2)
    assert len(got) == 1, (
        f"deal {target.id} delivered {len(got)} times after becoming a voucher, expected 1"
    )
