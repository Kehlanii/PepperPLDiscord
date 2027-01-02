from __future__ import annotations

import asyncio
import datetime
import logging
import re
from typing import Any

import pytest
from support.clock import local
from support.pepper import Deal
from support.sim import Sim, require
from support.steps import try_watch, watch

from utils.alerts import Judged, deals_title, judge
from utils.deal import Deal as StoredDeal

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


@pytest.mark.parametrize(
    "fault",
    [
        pytest.param(None, id="control"),
        pytest.param(("send", 500, 0, ""), id="send_500"),
        pytest.param(("fetch_user", 500, 0, ""), id="user_lookup_500"),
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
            id="free_za_darmo",
        ),
        pytest.param(
            0,
            "Bezpłatny procesor Ryzen 7",
            1,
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


@pytest.mark.parametrize(
    ("phrase", "title", "expected"),
    [
        pytest.param("rzym", "Loty do Rzymu", 1, id="rzym"),
        pytest.param("rzym", "Wakacje na Krzymie", 0, id="krzymie"),
        pytest.param(
            "SŁUCHAWKI",
            "Sluchawki Sony",
            1,
            id="upper_polish",
        ),
        pytest.param(
            "sluchawki", "Słuchawki Sony", 1, id="polish_letter"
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
            id="over_cap",
        ),
        pytest.param(
            "unpriced",
            "ryzen < 100",
            None,
            "2027-01-12 08:20",
            r"\b(price|cap)\b",
            id="unpriced",
        ),
        pytest.param(
            "too_old",
            "ryzen",
            99.99,
            "2027-01-10 02:00",
            r"\b(age|old|older|hours?)\b",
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


def reasons(sim: Sim, deal: Deal, phrase: str, user: int = 2) -> list[str]:
    prefix = f"deal {deal.id} not sent to user:{user} for '{phrase}': "
    return [
        message
        for record in sim.logged("INFO")
        if (message := record.getMessage()).startswith(prefix)
    ]


def not_sent(sim: Sim) -> list[str]:
    return [
        record.getMessage()
        for record in sim.logged("INFO")
        if "not sent to" in record.getMessage()
    ]


@pytest.mark.parametrize(
    ("phrase", "price", "published", "expected"),
    [
        pytest.param(
            "ryzen < 100", 150, PUBLISHED, "price 150 zł is over the cap of 100 zł", id="cap"
        ),
        pytest.param(
            "ryzen < 100",
            None,
            PUBLISHED,
            "no price given and the alert has a cap of 100 zł",
            id="unpriced",
        ),
        pytest.param("ryzen", 90, "2027-01-10 02:00", "older than 24 hours", id="age"),
    ],
)
def test_rejection_reason_is_logged_once(
    sim: Sim, phrase: str, price: int | None, published: str, expected: str
) -> None:
    sim.boot("2027-01-12 08:00")
    watch(sim, phrase)
    target = make_deal(price=price, published=published)
    sim.site.add(target)
    sim.run_until("2027-01-12 12:30")
    got = reasons(sim, target, "ryzen")
    assert len(got) == 1, f"expected one reason line for deal {target.id}, saw {got}"
    assert expected in got[0], f"reason line was {got[0]!r}, expected {expected!r}"
    assert not sim.discord.delivered(target, user=2), f"rejected deal {target.id} was delivered"


def test_phrase_added_after_delivery_gets_one_repeat_line(sim: Sim) -> None:
    sim.boot("2027-01-12 08:00")
    watch(sim, "ryzen")
    target = make_deal()
    sim.site.add(target)
    sim.run_until("2027-01-12 08:40")
    watch(sim, "procesor")
    sim.run_until("2027-01-12 12:45")
    added = reasons(sim, target, "procesor")
    assert [line.rsplit(": ", 1)[1] for line in added] == ["already delivered"], (
        f"expected one 'already delivered' line for procesor, saw {added}"
    )
    first = reasons(sim, target, "ryzen")
    assert not first, f"expected no line for the phrase the deal was sent for, saw {first}"
    got = sim.discord.delivered(target, user=2)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times, expected 1"


def test_normal_delivery_leaves_no_reason(sim: Sim) -> None:
    sim.boot("2027-01-12 08:00")
    watch(sim)
    target = make_deal()
    sim.site.add(target)
    sim.run_until("2027-01-12 10:00")
    got = sim.discord.delivered(target, user=2)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times, expected 1"
    assert not not_sent(sim), f"expected no 'not sent' line, saw {not_sent(sim)}"


def test_waiting_deal_is_delivered_while_the_feed_is_blocked(sim: Sim) -> None:
    sim.boot("2027-01-12 08:00")
    watch(sim)
    sim.discord.fail("send", 403, 50007, "Cannot send messages to this user")
    target = make_deal()
    sim.site.add(target)
    sim.run_until("2027-01-12 08:40")
    require("send" in sim.discord.fault_hits, "the closed DM fault was never hit")
    blocked_at = sim.now
    mark = len(sim.site.requests)
    sim.site.fail(403, "/rss/wszystkie")
    sim.run_until("2027-01-12 12:00")
    sim.discord.heal()
    sim.run_until("2027-01-12 13:00")
    got = sim.discord.delivered(target, user=2)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times, expected 1"
    asked = [r for r in sim.site.requests[mark:] if r.path_qs == "/rss/wszystkie"]
    statuses = {r.status for r in asked}
    assert statuses == {403}, f"expected only refused feed requests, saw {statuses}"
    # the owner cannot be told either, which is logged on its own
    errors = [record.getMessage() for record in sim.logged("ERROR", since=blocked_at)
              if record.name != "PepperBot.Notices"]
    assert len(errors) == len(asked), (
        f"expected one ERROR per feed request ({len(asked)}), saw {errors}"
    )


def test_removed_alert_drops_the_waiting_deal(sim: Sim) -> None:
    sim.boot("2027-01-12 08:00")
    watch(sim)
    sim.discord.fail("send", 403, 50007, "Cannot send messages to this user")
    target = make_deal()
    sim.site.add(target)
    sim.run_until("2027-01-12 08:40")
    require("send" in sim.discord.fault_hits, "the closed DM fault was never hit")
    sim.say(2, "p unwatch:ryzen")
    sim.discord.heal()
    sim.run_until("2027-01-12 10:00")
    got = sim.discord.delivered(target, user=2)
    assert not got, f"deal {target.id} arrived {len(got)} times after its alert was removed"
    dropped = [
        record.getMessage()
        for record in sim.logged("INFO")
        if "dropped" in record.getMessage() and str(target.id) in record.getMessage()
    ]
    assert len(dropped) == 1, f"expected one 'dropped' line, saw {dropped}"
    watch(sim)
    sim.run_until("2027-01-12 11:00")
    got = sim.discord.delivered(target, user=2)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times, expected 1"


def test_one_failing_delivery_does_not_stop_the_other_user(
    sim: Sim, monkeypatch: pytest.MonkeyPatch
) -> None:
    sim.boot("2027-01-12 08:00")
    watch(sim, user=2)
    watch(sim, user=3)
    original = sim.bot.outbox.flush

    async def flush(recipient: Any, render: Any, wanted: Any = None) -> Any:
        if recipient.user_id == 2:
            raise RuntimeError("broken delivery")
        return await original(recipient, render, wanted)

    monkeypatch.setattr(sim.bot.outbox, "flush", flush)
    first = make_deal(1400001)
    second = make_deal(1400002, published="2027-01-12 08:50")
    sim.site.add(first, second)
    for deal, until in ((first, "2027-01-12 08:40"), (second, "2027-01-12 09:10")):
        sim.run_until(until)
        got = sim.discord.delivered(deal, user=3)
        assert len(got) == 1, f"deal {deal.id} delivered {len(got)} times to user 3, expected 1"
    errors = [record.getMessage() for record in sim.logged("ERROR")]
    assert errors, "expected ERROR lines naming user:2, saw none"
    others = [message for message in errors if "user:2" not in message]
    assert not others, f"expected ERROR lines naming user:2 only, saw {others}"


@pytest.mark.parametrize(
    ("phrase", "english", "polish"),
    [
        pytest.param(
            "!!!",
            "❌ The phrase needs at least one letter or digit.",
            "❌ Fraza musi zawierać literę lub cyfrę.",
            id="no_words",
        ),
        pytest.param(
            "a" * 101,
            "❌ Phrase too long: max 100 characters.",
            "❌ Fraza jest za długa: najwyżej 100 znaków.",
            id="too_long",
        ),
    ],
)
def test_unusable_phrase_is_refused(sim: Sim, phrase: str, english: str, polish: str) -> None:
    sim.boot("2027-01-12 08:00")
    mark = len(sim.discord.messages)
    sim.say(2, f"p watch:{phrase}")
    replies = [message.text for message in sim.discord.messages[mark:]]
    assert english in replies, f"expected {english!r}, saw {replies}"
    mark = len(sim.discord.messages)
    sim.slash(2, "pepperwatch add", query=phrase)
    replies = [message.text for message in sim.discord.messages[mark:]]
    assert polish in replies, f"expected {polish!r}, saw {replies}"
    stored = sim.sql("SELECT query FROM alerts")
    assert not stored, f"expected no stored alert, saw {stored}"


def test_unwatch_with_a_long_query_is_answered(sim: Sim) -> None:
    sim.boot("2027-01-12 08:00")
    query = "a" * 1950
    mark = len(sim.logs)
    replies = replies_to(sim, f"p unwatch:{query}")
    expected = f"⚠️ Alert **{query[:99]}…** not found.\nUse `p alerts` to see your list."
    assert replies == [expected], f"replies were {replies!r}"
    errors = [record.getMessage() for record in sim.logged(logging.ERROR, since=mark)]
    assert not errors, f"the bot logged errors: {errors}"


def test_slash_remove_keeps_a_phrase_that_looks_like_the_text_command(sim: Sim) -> None:
    sim.boot("2027-01-12 08:00")
    mark = len(sim.discord.messages)
    require(sim.slash(2, "pepperwatch remove", query="p alerts x"), "remove was refused")
    replies = [message.text for message in sim.discord.messages[mark:]]
    expected = (
        "⚠️ Alert **p alerts x** not found.\n"
        "Use `/pepperwatch list` to see your list."
    )
    assert replies == [expected], f"replies were {replies!r}"


def test_many_deals_go_out_in_three_messages(sim: Sim) -> None:
    sim.boot("2027-01-12 08:00")
    watch(sim)
    deals = [make_deal(1400001 + index) for index in range(25)]
    sim.site.add(*deals)
    sim.run_until("2027-01-12 10:00")
    titles = [message.embeds[0]["title"] for message in sim.discord.sent(user=2) if message.embeds]
    expected = ["🚨 10 nowych okazji", "🚨 10 nowych okazji", "🚨 5 nowych okazji"]
    assert titles == expected, f"message titles were {titles}, expected {expected}"
    counts = {deal.id: len(sim.discord.delivered(deal, user=2)) for deal in deals}
    wrong = {deal_id: count for deal_id, count in counts.items() if count != 1}
    assert not wrong, f"deals not delivered exactly once: {wrong}"


def test_price_dropping_below_the_cap_delivers_once(sim: Sim) -> None:
    sim.boot("2027-01-12 08:00")
    watch(sim, "ryzen < 100")
    target = make_deal(price=150)
    sim.site.add(target)
    sim.run_until("2027-01-12 09:00")
    require(not sim.discord.delivered(target, user=2), "a deal over the cap was delivered")
    target.price = 90
    sim.run_until("2027-01-12 11:00")
    got = sim.discord.delivered(target, user=2)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times, expected 1"


def test_delivery_rows_name_the_message_that_shows_the_deal(sim: Sim) -> None:
    sim.boot("2027-01-12 08:00")
    watch(sim, user=2)
    watch(sim, user=3)
    deals = [make_deal(1400001), make_deal(1400002, published="2027-01-12 09:05")]
    sim.site.add(*deals)
    sim.run_until("2027-01-12 10:00")
    rows = sim.sql("SELECT recipient, thread_id, state, message_id FROM deliveries")
    assert len(rows) == 4, f"expected 4 delivery rows, saw {rows}"
    for recipient, thread_id, state, message_id in rows:
        user = int(recipient.removeprefix("user:"))
        shown = [message.id for message in sim.discord.delivered(thread_id, user=user)]
        assert (state, shown) == ("sent", [message_id]), (
            f"row {recipient}/{thread_id} is {state!r} with message {message_id}, shown in {shown}"
        )


def stored_deal(title: str = "Procesor Ryzen 7", price: float | None = 150.0) -> StoredDeal:
    return StoredDeal(
        thread_id=1400001,
        title=title,
        link="https://www.pepper.pl/promocje/procesor-1400001",
        posted_at=local(PUBLISHED),
        price=price,
    )


def test_judge_splits_phrases_into_accepted_and_refused() -> None:
    alerts: list[dict[str, Any]] = [
        {"query": "ryzen", "max_price": 100.0},
        {"query": "procesor", "max_price": None},
        {"query": "laptop", "max_price": None},
    ]
    got = judge(alerts, stored_deal())
    expected = Judged(("procesor",), (("ryzen", "price 150 zł is over the cap of 100 zł"),))
    assert got == expected, f"judge gave {got}, expected {expected}"


def test_judge_goes_on_after_a_phrase_that_does_not_match() -> None:
    alerts: list[dict[str, Any]] = [
        {"query": "laptop", "max_price": None},
        {"query": "ryzen", "max_price": None},
    ]
    assert judge(alerts, stored_deal()) == Judged(("ryzen",), ())


def test_judge_of_an_unmatched_deal_is_empty() -> None:
    got = judge([{"query": "ryzen", "max_price": None}], stored_deal("Kask rowerowy"))
    assert got == Judged((), ()), f"judge gave {got}, expected two empty tuples"


@pytest.mark.parametrize(
    ("count", "expected"),
    [
        (1, "🚨 1 nowa okazja"),
        (2, "🚨 2 nowe okazje"),
        (4, "🚨 4 nowe okazje"),
        (3, "🚨 3 nowe okazje"),
        (13, "🚨 13 nowych okazji"),
        (112, "🚨 112 nowych okazji"),
        (5, "🚨 5 nowych okazji"),
        (12, "🚨 12 nowych okazji"),
        (14, "🚨 14 nowych okazji"),
        (22, "🚨 22 nowe okazje"),
        (25, "🚨 25 nowych okazji"),
    ],
)
def test_title_uses_the_polish_plural(count: int, expected: str) -> None:
    got = deals_title(count)
    assert got == expected, f"deals_title({count}) gave {got!r}, expected {expected!r}"


def test_a_hanging_recipient_does_not_hold_up_the_others(sim: Sim) -> None:
    sim.boot("2027-01-12 08:00")
    watch(sim, user=3)
    first = make_deal(1400001, published="2027-01-12 08:05")
    sim.site.add(first)
    # user 3's DM must be open already: discord.py queues all DM openings in one bucket
    sim.run_until("2027-01-12 08:20")
    require(len(sim.discord.delivered(first, user=3)) == 1, "user 3 did not get the first deal")
    watch(sim, user=2)
    original = sim.discord.dispatch
    hung: list[datetime.datetime] = []

    async def dispatch(method: str, url: Any, body: Any) -> tuple[int, Any]:
        if url.path.endswith("/users/@me/channels") and str(body["recipient_id"]) == "2":
            if not hung:
                hung.append(sim.now)
                await asyncio.sleep(3600)
        return await original(method, url, body)

    sim.monkeypatch.setattr(sim.discord, "dispatch", dispatch)
    sim.run_until("2027-01-12 08:31")
    require(hung, "user 2's DM was never opened")
    second = make_deal(1400002, published="2027-01-12 08:35")
    sim.site.add(second)
    sim.run_until("2027-01-12 08:48")
    got = sim.discord.delivered(second, user=3)
    assert len(got) == 1, f"user 3 got deal {second.id} {len(got)} times by 08:48, expected 1"
    sim.run_until("2027-01-12 09:50")
    polls = [r.at for r in sim.site.requests if r.path_qs.startswith("/rss") and r.at >= hung[0]]
    gaps = [elapsed(late, early) for early, late in zip(polls, polls[1:], strict=False)]
    assert len(gaps) >= 4, f"feed polls during the hang were {polls}, expected at least 5"
    assert max(gaps) <= datetime.timedelta(minutes=16), (
        f"feed polls were {polls}, expected one every 15 minutes"
    )
    skipped = [
        record.getMessage()
        for record in sim.logged("WARNING")
        if "still runs" in record.getMessage()
    ]
    assert len(skipped) >= 3, f"skip warnings were {skipped}, expected one per skipped check"
    assert all("user:2" in line for line in skipped), f"{skipped} should name only user:2"
    counts = [len(sim.discord.delivered(deal, user=2)) for deal in (first, second)]
    assert counts == [1, 1], f"user 2 got the deals {counts} times, expected once each"


def waiting_deal(sim: Sim) -> Deal:
    sim.discord.fail("send", 403, 50007, "Cannot send messages to this user")
    target = make_deal()
    sim.site.add(target)
    sim.run_until("2027-01-12 08:40")
    require("send" in sim.discord.fault_hits, "the closed DM fault was never hit")
    sim.discord.heal()
    return target


def test_alerts_changed_during_a_check_keep_the_waiting_deal(sim: Sim) -> None:
    sim.boot("2027-01-12 08:00")
    watch(sim)
    target = waiting_deal(sim)
    bot = sim.bot
    original = bot.outbox.offer
    changed: list[bool] = []

    async def offer(recipient: Any, deals: Any) -> None:
        await original(recipient, deals)
        if not changed:
            changed.append(True)
            await bot.db.remove_alert(2, "ryzen")
            await bot.db.add_alert(2, "procesor")

    sim.monkeypatch.setattr(bot.outbox, "offer", offer)
    sim.run_until("2027-01-12 09:00")
    got = sim.discord.delivered(target, user=2)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times, expected 1"
    text = got[0].text
    assert "**procesor**" in text, f"message was {text!r}, expected the new alert"
    assert "**ryzen**" not in text, f"message was {text!r}, expected no removed alert"


def test_unreadable_alerts_leave_the_waiting_deal(sim: Sim) -> None:
    sim.boot("2027-01-12 08:00")
    watch(sim)
    target = waiting_deal(sim)
    original: Any = sim.bot.db.get_user_alerts
    broken = [True]

    async def get_user_alerts(user_id: int) -> list[dict[str, Any]]:
        if broken:
            raise RuntimeError("database is locked")
        found: list[dict[str, Any]] = await original(user_id)
        return found

    sim.monkeypatch.setattr(sim.bot.db, "get_user_alerts", get_user_alerts)
    sim.run_until("2027-01-12 09:00")
    rows = sim.sql("SELECT state FROM deliveries")
    assert rows == [("waiting",)], f"delivery rows were {rows}, expected one waiting"
    errors = [record.getMessage() for record in sim.logged("ERROR")]
    assert any("user:2" in line for line in errors), f"ERROR lines {errors} do not name user:2"
    broken.clear()
    sim.run_until("2027-01-12 09:20")
    got = sim.discord.delivered(target, user=2)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times, expected 1"


def test_phrases_in_the_message_keep_the_order_they_were_added(sim: Sim) -> None:
    sim.boot("2027-01-12 08:00")
    watch(sim, "ryzen")
    watch(sim, "procesor")
    original: Any = sim.bot.db.get_user_alerts

    async def get_user_alerts(user_id: int) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = await original(user_id)
        return found[::-1]

    sim.monkeypatch.setattr(sim.bot.db, "get_user_alerts", get_user_alerts)
    target = make_deal()
    sim.site.add(target)
    sim.run_until("2027-01-12 09:00")
    got = sim.discord.delivered(target, user=2)
    assert len(got) == 1, f"deal {target.id} delivered {len(got)} times, expected 1"
    assert "Dla: **ryzen**, **procesor**" in got[0].text, (
        f"message was {got[0].text!r}, expected ryzen before procesor"
    )


def replies_to(sim: Sim, text: str) -> list[str]:
    mark = len(sim.discord.messages)
    sim.say(2, text)
    return [message.text for message in sim.discord.messages[mark:]]


@pytest.mark.parametrize(
    ("written", "cap"),
    [
        ("100", 100.0),
        ("100,50", 100.5),
        ("99.99 zł", 99.99),
        ("99.99zl", 99.99),
        ("100 ZŁ", 100.0),
        ("1 299 PLN", 1299.0),
        ("1 299,50", 1299.5),
        ("1.000", 1000.0),
        ("1.299 zł", 1299.0),
        ("1,299", 1299.0),
        ("12.345.678", 12345678.0),
        ("0", 0.0),
    ],
)
def test_price_cap_forms_are_read(sim: Sim, written: str, cap: float) -> None:
    sim.boot("2027-01-12 08:00")
    replies = replies_to(sim, f"p watch:ryzen < {written}")
    stored = sim.sql("SELECT query, max_price FROM alerts")
    assert stored == [("ryzen", cap)], f"stored {stored}, expected ryzen with cap {cap}"
    assert any(f"(< {cap} zł)" in reply for reply in replies), (
        f"replies were {replies}, expected one with the cap {cap}"
    )


@pytest.mark.parametrize(
    "written",
    ["abc", "nan", "inf", "-5", "", "100 eur", "1e3", "1_000", "100 zł zł", "< 100", "1,299.50"]
    + ["1 2", "1.2345", "0.500", "."],
)
def test_unreadable_price_cap_is_refused(sim: Sim, written: str) -> None:
    sim.boot("2027-01-12 08:00")
    replies = replies_to(sim, f"p watch:ryzen < {written}")
    expected = "❌ Cannot read the price. Example: `p watch:ryzen < 100`"
    assert replies == [expected], f"replies were {replies}, expected {expected!r}"
    stored = sim.sql("SELECT query FROM alerts")
    assert not stored, f"stored {stored}, expected nothing"


def test_alert_list_shows_a_cap_of_zero(sim: Sim) -> None:
    sim.boot("2027-01-12 08:00")
    watch(sim, "ryzen < 0")
    text = "\n".join(replies_to(sim, "p alerts"))
    assert "< 0.0 zł" in text, f"alert list was {text!r}, expected the cap of 0"
    assert "Any price" not in text, f"alert list was {text!r}, expected no 'Any price'"


BAD_SLASH_PRICE = "❌ Nieprawidłowa cena. Podaj liczbę od 0 wzwyż."


@pytest.mark.parametrize(
    "price",
    [
        pytest.param(-1, id="negative"),
        pytest.param(-0.01, id="small_negative"),
        pytest.param(float("nan"), id="nan"),
        pytest.param(float("inf"), id="inf"),
        pytest.param(float("-inf"), id="negative_inf"),
    ],
)
def test_unusable_slash_price_is_refused(sim: Sim, price: float) -> None:
    sim.boot("2027-01-12 08:00")
    mark = len(sim.discord.messages)
    sim.slash(2, "pepperwatch add", query="ryzen", max_price=price)
    replies = [message.text for message in sim.discord.messages[mark:]]
    assert replies == [BAD_SLASH_PRICE], f"replies were {replies}, expected {BAD_SLASH_PRICE!r}"
    stored = sim.sql("SELECT user_id, query, max_price FROM alerts")
    assert not stored, f"stored {stored}, expected nothing"


def test_bad_slash_price_wins_over_an_empty_phrase(sim: Sim) -> None:
    sim.boot("2027-01-12 08:00")
    mark = len(sim.discord.messages)
    sim.slash(2, "pepperwatch add", query="", max_price=-1)
    replies = [message.text for message in sim.discord.messages[mark:]]
    assert replies == [BAD_SLASH_PRICE], f"replies were {replies}, expected {BAD_SLASH_PRICE!r}"
    stored = sim.sql("SELECT query FROM alerts")
    assert not stored, f"stored {stored}, expected nothing"


def test_unusable_slash_price_keeps_the_stored_alert(sim: Sim) -> None:
    sim.boot("2027-01-12 08:00")
    watch(sim, "ryzen < 100")
    mark = len(sim.discord.messages)
    sim.slash(2, "pepperwatch add", query="ryzen", max_price=-1)
    replies = [message.text for message in sim.discord.messages[mark:]]
    assert replies == [BAD_SLASH_PRICE], f"replies were {replies}, expected {BAD_SLASH_PRICE!r}"
    stored = sim.sql("SELECT query, max_price FROM alerts")
    assert stored == [("ryzen", 100.0)], f"stored {stored}, expected ryzen with cap 100"


@pytest.mark.parametrize(
    ("price", "expected"),
    [
        pytest.param(0.0, 0.0, id="zero"),
        pytest.param(99.99, 99.99, id="ordinary"),
        pytest.param(None, None, id="no_price"),
    ],
)
def test_slash_price_limit_is_stored_as_given(
    sim: Sim, price: float | None, expected: float | None
) -> None:
    sim.boot("2027-01-12 08:00")
    sim.slash(2, "pepperwatch add", query="ryzen", max_price=price)
    stored = sim.sql("SELECT query, max_price FROM alerts")
    assert stored == [("ryzen", expected)], f"stored {stored}, expected ryzen with cap {expected}"


def test_slash_price_cap_filters_deals(sim: Sim) -> None:
    sim.boot("2027-01-12 08:00")
    require(sim.slash(2, "pepperwatch add", query="ryzen", max_price=100), "add was refused")
    too_expensive = make_deal(1400001, price=101)
    cheap = make_deal(1400002, price=99)
    sim.site.add(too_expensive, cheap)
    sim.run_until("2027-01-12 10:00")
    require(
        not sim.discord.delivered(too_expensive, user=2),
        f"deal {too_expensive.id} over the cap was delivered",
    )
    got = sim.discord.delivered(cheap, user=2)
    assert len(got) == 1, f"deal {cheap.id} delivered {len(got)} times, expected 1"
