"""Present behaviour that depends on an open design decision. Change these with the decision."""

from __future__ import annotations

import datetime
from typing import Any

import pytest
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


def crash_during_first_send(sim: Sim, path: str, accepted: bool) -> int:
    when = f"{DAY_ONE} 07:30" if path == "flight" else f"{DAY_ONE} 08:00"
    deal = setup(sim, path, when)
    sim.discord.crash_on_send(accepted=accepted)
    sim.run_until(f"{DAY_ONE} 10:30" if path == "flight" else f"{DAY_ONE} 09:10")
    require(not sim.alive, "the process survived the crash on send")
    require(
        len(delivered(sim, path, deal)) == int(accepted),
        "the message state before the crash was not the planned one",
    )
    sim.boot(sim.now + datetime.timedelta(minutes=1))
    if path == "flight":
        sim.skip_to(f"{DAY_TWO} 07:30")
        sim.run_until(f"{DAY_TWO} 10:30")
    else:
        sim.run_for(hours=2)
    return len(delivered(sim, path, deal))


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        pytest.param("alert", 1, id="alert"),
        pytest.param("category", 2, id="category"),
        pytest.param("flight", 1, id="flight"),
    ],
)
def test_deliveries_after_a_crash_behind_the_accepted_message(
    sim: Sim, path: str, expected: int
) -> None:
    got = crash_during_first_send(sim, path, accepted=True)
    assert got == expected, (
        f"deal {DEAL_ID} shown {got} times on the {path} path, expected {expected}"
    )


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        pytest.param("alert", 0, id="alert"),
        pytest.param("category", 1, id="category"),
        pytest.param("flight", 0, id="flight"),
    ],
)
def test_deliveries_after_a_crash_before_the_message_is_accepted(
    sim: Sim, path: str, expected: int
) -> None:
    got = crash_during_first_send(sim, path, accepted=False)
    assert got == expected, (
        f"deal {DEAL_ID} shown {got} times on the {path} path, expected {expected}"
    )


def test_two_phrases_for_the_same_deal_send_it_twice(sim: Sim) -> None:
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
    assert len(got) == 2, (
        f"deal {deal.id} delivered {len(got)} times to a user watching ryzen and procesor, "
        "expected 2"
    )


def test_readded_alert_sends_the_deal_again(sim: Sim) -> None:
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
    assert len(got) == 2, (
        f"deal {deal.id} delivered {len(got)} times after the alert was removed and added "
        "again, expected 2"
    )


def test_deal_older_than_a_day_is_sent_once_it_warms_up(sim: Sim) -> None:
    sim.boot(f"{DAY_ONE} 08:00")
    deal = Deal(
        DEAL_ID,
        "Procesor Ryzen 7",
        published="2027-01-11 02:00",
        temperature=10,
        groups=(SLUG,),
    )
    sim.site.add(deal)
    watch(sim, "ryzen")
    sim.run_until(f"{DAY_ONE} 08:20")
    require(
        not sim.discord.delivered(deal, user=USER),
        "the cold deal was delivered before it reached 50 degrees",
    )
    deal.temperature = 60
    sim.run_until(f"{DAY_ONE} 08:50")
    got = sim.discord.delivered(deal, user=USER)
    assert len(got) == 1, (
        f"deal {deal.id} published 30 hours earlier delivered {len(got)} times after warming "
        "up, expected 1"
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


def test_deal_refused_by_a_closed_dm_is_not_sent_later(sim: Sim) -> None:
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
    sim.run_until(f"{DAY_ONE} 08:50")
    require("send" in sim.discord.fault_hits, "the closed DM fault was never hit")
    sim.discord.heal()
    sim.run_until(f"{DAY_ONE} 12:00")
    got = sim.discord.delivered(target, user=USER)
    assert len(got) == 0, (
        f"deal {target.id} delivered {len(got)} times after the DM was open again, expected 0"
    )
