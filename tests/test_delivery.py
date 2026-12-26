"""How often one deal may reach one recipient."""

from __future__ import annotations

import datetime
import re
from collections.abc import Callable
from typing import Any

import pytest
from support.marks import failing
from support.pepper import Deal
from support.sim import Sim, require
from support.steps import add_schedule, watch

SLUG = "podzespoly-komputerowe"
FLIGHT_SLUG = "bilety-lotnicze"
CHANNEL = 1001
FLIGHT_CHANNEL = 1002
USER = 2
DEAL_ID = 1400001
DAY_ONE = "2027-01-12"
DAY_TWO = "2027-01-13"
A2_F3 = "A2/F3: a crash while sending loses or repeats the deal"
C5_REASON = "C5: a restart longer than the window skips the digest"
C1_REASON = "C1: a digest never needs a second message"
REPEAT_REASON = "design: the category digest repeats a message it was unsure about"


def unwatch(sim: Sim, query: str = "ryzen") -> None:
    mark = len(sim.discord.messages)
    sim.say(USER, f"p unwatch:{query}")
    require(
        any("Stopped watching" in message.text for message in sim.discord.messages[mark:]),
        f"user {USER} could not stop watching {query!r}",
    )


def setup(sim: Sim, path: str, when: str) -> Deal:
    sim.env["FLIGHT_CHANNEL_ID"] = str(FLIGHT_CHANNEL)
    sim.boot(when)
    group = FLIGHT_SLUG if path == "flight" else SLUG
    deal = Deal(
        DEAL_ID,
        "Procesor Ryzen 7",
        published=f"{when[:10]} 06:00",
        temperature=300,
        groups=(group,),
    )
    sim.site.add(deal)
    if path == "alert":
        watch(sim)
    elif path == "category":
        add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    return deal


def delivered(sim: Sim, path: str, deal: Deal) -> list[Any]:
    if path == "alert":
        return sim.discord.delivered(deal, user=USER)
    if path == "category":
        return sim.discord.delivered(deal, channel=CHANNEL)
    return sim.discord.delivered(deal, channel=FLIGHT_CHANNEL)


def block_history(sim: Sim, refusal: str = "forbidden") -> Callable[[], None]:
    def block() -> None:
        if refusal == "forbidden":
            sim.discord.fail("history", 403, 50001, "Missing Access")
        else:
            sim.discord.fail("history", 200)

    return block


def crash_during_first_send(
    sim: Sim,
    path: str,
    accepted: bool,
    downtime: int,
    before_boot: Callable[[], None] | None = None,
) -> tuple[int, int]:
    when = f"{DAY_ONE} 07:30" if path == "flight" else f"{DAY_ONE} 08:00"
    deal = setup(sim, path, when)
    sim.discord.crash_on_send(accepted=accepted)
    sim.run_until(f"{DAY_ONE} 10:30" if path == "flight" else f"{DAY_ONE} 09:10")
    require(not sim.alive, "the process survived the crash on send")
    require(
        len(delivered(sim, path, deal)) == int(accepted),
        "the message state before the crash was not the planned one",
    )
    if before_boot is not None:
        before_boot()
    sim.boot(sim.now + datetime.timedelta(minutes=downtime))
    if path == "flight":
        sim.run_until(f"{DAY_ONE} 23:00")
    else:
        sim.run_for(hours=2)
    first = len(delivered(sim, path, deal))
    sim.skip_to(f"{DAY_TWO} 07:30")
    sim.run_until(f"{DAY_TWO} 10:30")
    return first, len(delivered(sim, path, deal))


@pytest.mark.parametrize(
    ("path", "accepted", "downtime"),
    [
        pytest.param("alert", True, 1, id="alert-accepted-1"),
        pytest.param("alert", True, 60, id="alert-accepted-60"),
        pytest.param("alert", False, 1, marks=failing(A2_F3), id="alert-refused-1"),
        pytest.param("alert", False, 60, marks=failing(A2_F3), id="alert-refused-60"),
        pytest.param("category", True, 1, marks=failing(REPEAT_REASON), id="category-accepted-1"),
        pytest.param("category", True, 60, marks=failing(REPEAT_REASON), id="category-accepted-60"),
        pytest.param("category", False, 1, id="category-refused-1"),
        pytest.param("category", False, 60, marks=failing(C5_REASON), id="category-refused-60"),
        pytest.param("flight", True, 1, id="flight-accepted-1"),
        pytest.param("flight", True, 60, id="flight-accepted-60"),
        pytest.param("flight", False, 1, marks=failing(A2_F3), id="flight-refused-1"),
        pytest.param("flight", False, 60, marks=failing(A2_F3), id="flight-refused-60"),
    ],
)
def test_crash_while_sending_delivers_exactly_once(
    sim: Sim, path: str, accepted: bool, downtime: int
) -> None:
    first, second = crash_during_first_send(sim, path, accepted, downtime)
    assert (first, second) == (1, 1), (
        f"deal {DEAL_ID} shown {first} times on the {path} path after a "
        f"{'accepted' if accepted else 'refused'} crash and {downtime} minutes down, "
        f"then {second} times the next morning, expected 1 and 1"
    )


@pytest.mark.parametrize(
    ("path", "accepted", "refusal"),
    [
        pytest.param("alert", True, "forbidden", id="alert-accepted-forbidden"),
        pytest.param("alert", True, "empty", id="alert-accepted-empty"),
        pytest.param(
            "alert", False, "forbidden", marks=failing(A2_F3), id="alert-refused-forbidden"
        ),
        pytest.param("alert", False, "empty", marks=failing(A2_F3), id="alert-refused-empty"),
        pytest.param(
            "category",
            True,
            "forbidden",
            marks=failing(REPEAT_REASON),
            id="category-accepted-forbidden",
        ),
        pytest.param(
            "category",
            True,
            "empty",
            marks=failing(REPEAT_REASON),
            id="category-accepted-empty",
        ),
        pytest.param(
            "category",
            False,
            "forbidden",
            marks=failing(C5_REASON),
            id="category-refused-forbidden",
        ),
        pytest.param(
            "category", False, "empty", marks=failing(C5_REASON), id="category-refused-empty"
        ),
        pytest.param("flight", True, "forbidden", id="flight-accepted-forbidden"),
        pytest.param("flight", True, "empty", id="flight-accepted-empty"),
        pytest.param(
            "flight", False, "forbidden", marks=failing(A2_F3), id="flight-refused-forbidden"
        ),
        pytest.param("flight", False, "empty", marks=failing(A2_F3), id="flight-refused-empty"),
    ],
)
def test_crash_with_unreadable_history_never_loses_the_deal(
    sim: Sim, path: str, accepted: bool, refusal: str
) -> None:
    first, second = crash_during_first_send(
        sim, path, accepted, 60, before_boot=block_history(sim, refusal)
    )
    allowed = (1, 2) if accepted else (1,)
    assert all((first in allowed, second == first)), (
        f"deal {DEAL_ID} shown {first} times on the {path} path with {refusal} history, "
        f"then {second} times the next morning, expected {allowed} and unchanged"
    )


@pytest.mark.parametrize(
    "path",
    [
        pytest.param("alert", id="alert"),
        pytest.param("category", marks=failing(REPEAT_REASON), id="category"),
        pytest.param("flight", id="flight"),
    ],
)
def test_quick_restart_with_unreadable_history_does_not_repeat(sim: Sim, path: str) -> None:
    first, second = crash_during_first_send(
        sim, path, True, 1, before_boot=block_history(sim, "forbidden")
    )
    assert (first, second) == (1, 1), (
        f"deal {DEAL_ID} shown {first} times on the {path} path after a quick restart with "
        f"forbidden history, then {second} times the next morning, expected 1 and 1"
    )


@failing("design: two phrases still send the deal twice")
def test_two_phrases_for_one_deal_send_one_message_naming_both(sim: Sim) -> None:
    sim.boot(f"{DAY_ONE} 08:00")
    deal = Deal(
        DEAL_ID,
        "Procesor Ryzen 7",
        published=f"{DAY_ONE} 06:00",
        temperature=300,
        groups=(SLUG,),
    )
    sim.site.add(deal)
    watch(sim, "ryzen")
    watch(sim, "procesor")
    sim.run_until(f"{DAY_ONE} 09:00")
    got = sim.discord.delivered(deal, user=USER)
    text = ""
    if got:
        text = re.sub(r"https?://[^\s)]+", "", got[0].text).lower().replace(deal.title.lower(), "")
    missing = [phrase for phrase in ("ryzen", "procesor") if phrase not in text]
    assert (len(got), missing) == (1, []), (
        f"deal {deal.id} delivered {len(got)} times to a user watching ryzen and procesor, "
        f"expected 1 message naming both, missing {missing}"
    )


@failing("design: a removed alert forgets what it sent")
def test_readded_alert_does_not_repeat_the_deal(sim: Sim) -> None:
    deal = setup(sim, "alert", f"{DAY_ONE} 08:00")
    sim.run_until(f"{DAY_ONE} 08:20")
    require(
        len(sim.discord.delivered(deal, user=USER)) == 1,
        "the alert did not deliver the deal before it was removed",
    )
    unwatch(sim, "ryzen")
    watch(sim, "ryzen")
    sim.run_until(f"{DAY_ONE} 08:50")
    got = sim.discord.delivered(deal, user=USER)
    assert len(got) == 1, (
        f"deal {deal.id} delivered {len(got)} times after the alert was removed and added "
        "again, expected 1"
    )


def test_manual_category_run_is_not_recorded(sim: Sim) -> None:
    deal = setup(sim, "category", f"{DAY_ONE} 08:00")
    sim.say(USER, f"p cat run:{SLUG}", admin=True)
    require(
        len(sim.discord.delivered(deal, channel=CHANNEL)) == 1,
        "the manual run sent no digest",
    )
    sim.run_until(f"{DAY_ONE} 09:10")
    got = sim.discord.delivered(deal, channel=CHANNEL)
    assert len(got) == 2, (
        f"deal {deal.id} shown {len(got)} times after a manual run and the scheduled "
        "digest, expected 2"
    )


@failing("design: a refused deal is never tried again")
def test_closed_dm_is_retried_while_the_deal_is_fresh(sim: Sim) -> None:
    sim.boot(f"{DAY_ONE} 08:00")
    watch(sim)
    sim.run_until(f"{DAY_ONE} 08:10")
    target = Deal(
        DEAL_ID,
        "Procesor Ryzen 7",
        published=f"{DAY_ONE} 06:00",
        temperature=300,
        groups=(SLUG,),
    )
    sim.site.add(target)
    sim.run_until(f"{DAY_ONE} 08:12")
    sim.discord.fail("send", 403, 50007, "Cannot send messages to this user")
    sim.run_until(f"{DAY_ONE} 20:00")
    require("send" in sim.discord.fault_hits, "the closed DM fault was never hit")
    require(
        not sim.discord.delivered(target, user=USER),
        "a deal was delivered while the DM was closed",
    )
    sim.discord.heal()
    sim.run_until(f"{DAY_ONE} 21:00")
    got = sim.discord.delivered(target, user=USER)
    assert len(got) == 1, (
        f"deal {target.id} delivered {len(got)} times after the DM was open again, expected 1"
    )


@failing("design: a deal that could not be delivered leaves no trace")
def test_closed_dm_expires_after_a_day(sim: Sim) -> None:
    sim.boot(f"{DAY_ONE} 08:00")
    watch(sim)
    target = Deal(
        DEAL_ID,
        "Procesor Ryzen 7",
        published=f"{DAY_ONE} 06:00",
        temperature=300,
        groups=(SLUG,),
    )
    sim.site.add(target)
    sim.run_until(f"{DAY_ONE} 08:12")
    sim.discord.fail("send", 403, 50007, "Cannot send messages to this user")
    sim.run_until(f"{DAY_TWO} 06:50")
    require("send" in sim.discord.fault_hits, "the closed DM fault was never hit")
    sim.run_until(f"{DAY_TWO} 07:00")
    sim.discord.heal()
    sim.run_until(f"{DAY_TWO} 09:00")
    require(not sim.discord.delivered(target, user=USER), "an expired deal was delivered")
    records = sim.logged("INFO", since=f"{DAY_TWO} 05:45")
    named = [record.getMessage() for record in records if str(target.id) in record.getMessage()]
    expired = [message for message in named if "expired" in message.lower()]
    assert expired, (
        f"no INFO record since {DAY_TWO} 05:45 names deal {target.id} and says expired; "
        f"records naming it: {named}"
    )


@pytest.mark.parametrize(
    "accepted",
    [
        pytest.param(True, marks=failing(C1_REASON), id="accepted"),
        pytest.param(False, marks=failing(C1_REASON), id="refused"),
    ],
)
def test_crash_between_two_digest_messages(sim: Sim, accepted: bool) -> None:
    sim.env["FLIGHT_CHANNEL_ID"] = str(FLIGHT_CHANNEL)
    sim.boot(f"{DAY_ONE} 08:00")
    old = Deal(
        DEAL_ID,
        "Stary zasilacz",
        published="2027-01-02 08:00",
        temperature=900,
        groups=(SLUG,),
    )
    sim.site.add(old)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    deals = [
        Deal(
            DEAL_ID + 1 + index,
            f"Okazja numer {index}",
            published=f"{DAY_ONE} 08:20",
            temperature=300 + index,
            groups=(SLUG,),
        )
        for index in range(13)
    ]
    sim.site.add(*deals)
    sim.discord.crash_on_send(accepted=accepted, after=1)
    sim.run_until(f"{DAY_ONE} 09:10")
    sent = sim.discord.sent(channel=CHANNEL)
    assert not sim.alive, (
        f"the bot survived the send crash: {len(sent)} messages in channel {CHANNEL} by 09:10, "
        f"expected it to die on the second digest message"
    )
    sim.boot(sim.now + datetime.timedelta(hours=1))
    sim.run_for(hours=2)
    counts = {deal.id: len(sim.discord.delivered(deal, channel=CHANNEL)) for deal in [old, *deals]}
    wrong = {deal_id: count for deal_id, count in counts.items() if count != 1}
    assert not wrong, (
        f"deals delivered {wrong} times after the crash and restart, expected every one of "
        f"the {len(counts)} deals exactly once"
    )


def test_one_phrase_over_its_cap_does_not_hide_the_other(sim: Sim) -> None:
    sim.env["FLIGHT_CHANNEL_ID"] = str(FLIGHT_CHANNEL)
    sim.boot(f"{DAY_ONE} 08:00")
    watch(sim, "ryzen < 100")
    watch(sim, "procesor")
    target = Deal(
        DEAL_ID,
        "Procesor Ryzen 7",
        price=150,
        published=f"{DAY_ONE} 08:20",
        temperature=300,
        groups=(SLUG,),
    )
    sim.site.add(target)
    sim.run_until(f"{DAY_ONE} 09:00")
    got = sim.discord.delivered(target, user=USER)
    assert len(got) == 1, (
        f"deal {target.id} delivered {len(got)} times to a user watching 'ryzen < 100' and "
        f"'procesor', expected 1"
    )
