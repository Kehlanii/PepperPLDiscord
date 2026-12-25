from __future__ import annotations

import pytest
from support.marks import failing
from support.pepper import Deal
from support.sim import Sim, require

CHANNEL = 1001
FLIGHT_CHANNEL = 1002
SLUG = "podzespoly-komputerowe"
FLIGHT_SLUG = "bilety-lotnicze"
ADMIN = 2
MEMBER = 3

F9 = "F9: any member can trigger /flynow"
X7 = "X7: any member can delete the bot's messages with /pepperclean"
X8 = "X8: any member can delete the bot's messages with p clean"


def category_deal(deal_id: int = 1400001) -> Deal:
    return Deal(
        id=deal_id,
        title="Karta graficzna RTX",
        published="2027-01-12 06:00",
        temperature=300,
        groups=(SLUG,),
    )


def flight_deal(deal_id: int = 1400001) -> Deal:
    return Deal(
        id=deal_id,
        title="Lot do Rzymu",
        published="2027-01-12 06:00",
        temperature=300,
        groups=(FLIGHT_SLUG,),
    )


def boot_sim(sim: Sim) -> None:
    sim.env["FLIGHT_CHANNEL_ID"] = str(FLIGHT_CHANNEL)
    sim.boot("2027-01-12 12:00")


def add_schedule(sim: Sim, text: str) -> None:
    mark = len(sim.discord.messages)
    sim.say(ADMIN, f"p cat add:{text}", admin=True)
    require(
        any("Added" in message.text for message in sim.discord.messages[mark:]),
        f"schedule {text!r} was not accepted",
    )


def scheduled_digest(sim: Sim) -> Deal:
    deal = category_deal()
    sim.site.add(deal)
    add_schedule(sim, f"{SLUG} daily 12:05 <#{CHANNEL}>")
    sim.run_until("2027-01-12 12:10")
    require(
        len(sim.discord.delivered(deal, channel=CHANNEL)) == 1,
        f"deal {deal.id} was not delivered by the 12:05 category digest",
    )
    return deal


def kept_digests(sim: Sim, deal: Deal) -> int:
    return len(
        [message for message in sim.discord.delivered(deal, channel=CHANNEL) if not message.deleted]
    )


@pytest.mark.parametrize(
    ("user", "admin", "expected"),
    [
        pytest.param(ADMIN, True, 1, id="control"),
        pytest.param(MEMBER, False, 0, marks=failing(F9), id="member"),
    ],
)
def test_flynow_only_for_admin(sim: Sim, user: int, admin: bool, expected: int) -> None:
    """F9: /flynow posts the flight digest only for an administrator."""
    boot_sim(sim)
    deal = flight_deal()
    sim.site.add(deal)
    accepted = sim.slash(user, "flynow", admin=admin, channel=CHANNEL)
    require(accepted or not admin, "the admin was refused /flynow")
    got = sim.discord.delivered(deal, channel=CHANNEL)
    assert len(got) == expected, (
        f"user {user} produced {len(got)} flight digests in channel {CHANNEL}, expected {expected}"
    )


@pytest.mark.parametrize(
    ("user", "admin", "expected"),
    [
        pytest.param(ADMIN, True, 0, id="control"),
        pytest.param(MEMBER, False, 1, marks=failing(X7), id="member"),
    ],
)
def test_pepperclean_only_for_admin(sim: Sim, user: int, admin: bool, expected: int) -> None:
    """X7: /pepperclean deletes the bot's digest only for an administrator."""
    boot_sim(sim)
    deal = scheduled_digest(sim)
    sim.slash(user, "pepperclean", admin=admin, channel=CHANNEL, limit=20)
    kept = kept_digests(sim, deal)
    assert kept == expected, (
        f"user {user} left {kept} digest messages of deal {deal.id} in channel {CHANNEL}, "
        f"expected {expected}"
    )


@pytest.mark.parametrize(
    ("user", "admin", "expected"),
    [
        pytest.param(ADMIN, True, 0, id="control"),
        pytest.param(MEMBER, False, 1, marks=failing(X8), id="member"),
    ],
)
def test_p_clean_only_for_admin(sim: Sim, user: int, admin: bool, expected: int) -> None:
    """X8: p clean deletes the bot's digest only for an administrator."""
    boot_sim(sim)
    deal = scheduled_digest(sim)
    sim.say(user, "p clean 20", admin=admin, channel=CHANNEL)
    kept = kept_digests(sim, deal)
    assert kept == expected, (
        f"user {user} left {kept} digest messages of deal {deal.id} in channel {CHANNEL}, "
        f"expected {expected}"
    )


@pytest.mark.parametrize(
    ("user", "admin", "expected"),
    [
        pytest.param(ADMIN, True, 1, id="control"),
        pytest.param(MEMBER, False, 0, id="member"),
    ],
)
def test_p_fly_only_for_admin(sim: Sim, user: int, admin: bool, expected: int) -> None:
    boot_sim(sim)
    deal = flight_deal()
    sim.site.add(deal)
    sim.say(user, "p fly", admin=admin, channel=CHANNEL)
    got = sim.discord.delivered(deal, channel=FLIGHT_CHANNEL)
    assert len(got) == expected, (
        f"user {user} produced {len(got)} flight digests in channel {FLIGHT_CHANNEL}, "
        f"expected {expected}"
    )


@pytest.mark.parametrize(
    ("user", "admin", "expected"),
    [
        pytest.param(ADMIN, True, 1, id="control"),
        pytest.param(MEMBER, False, 0, id="member"),
    ],
)
def test_category_trigger_only_for_admin(sim: Sim, user: int, admin: bool, expected: int) -> None:
    boot_sim(sim)
    deal = category_deal()
    sim.site.add(deal)
    add_schedule(sim, f"{SLUG} daily 23:00 <#{CHANNEL}>")
    sim.slash(user, "category trigger", admin=admin, slug=SLUG)
    got = sim.discord.delivered(deal, channel=CHANNEL)
    assert len(got) == expected, (
        f"user {user} produced {len(got)} category digests in channel {CHANNEL}, expected {expected}"
    )
