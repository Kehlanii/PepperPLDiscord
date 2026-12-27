from __future__ import annotations

import asyncio
import logging
from typing import cast

import discord
import pytest
from discord import app_commands
from support.pepper import Deal
from support.sim import Sim, require
from support.steps import add_schedule

from utils.permissions import answer_command_error

CHANNEL = 1001
FLIGHT_CHANNEL = 1002
SLUG = "podzespoly-komputerowe"
FLIGHT_SLUG = "bilety-lotnicze"
ADMIN = 2
MEMBER = 3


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
        pytest.param(MEMBER, False, 0, id="member"),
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
        pytest.param(MEMBER, False, 1, id="member"),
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
        pytest.param(MEMBER, False, 1, id="member"),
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


@pytest.mark.parametrize(
    ("kind", "command", "answer"),
    [
        pytest.param("slash", "flynow", "❌ Tylko dla administratora.", id="flynow"),
        pytest.param("slash", "pepperclean", "❌ Tylko dla administratora.", id="pepperclean"),
        pytest.param("text", "clean 20", "❌ Admin only.", id="p_clean"),
    ],
)
def test_member_is_refused_with_an_answer(
    sim: Sim, kind: str, command: str, answer: str
) -> None:
    boot_sim(sim)
    mark = len(sim.logs)
    messages = len(sim.discord.messages)
    if kind == "slash":
        sim.slash(MEMBER, command, admin=False, channel=CHANNEL)
    else:
        sim.say(MEMBER, f"p {command}", admin=False, channel=CHANNEL)
    answers = [message.text for message in sim.discord.messages[messages:]]
    assert any(answer in text for text in answers), f"the member got {answers}"
    errors = [record.getMessage() for record in sim.logged(logging.ERROR, since=mark)]
    assert not errors, f"the bot logged errors: {errors}"


def test_admin_p_clean_still_deletes(sim: Sim) -> None:
    boot_sim(sim)
    deal = scheduled_digest(sim)
    sim.say(ADMIN, "p clean 20", admin=True, channel=CHANNEL)
    kept = kept_digests(sim, deal)
    assert kept == 0, f"p clean left {kept} digest messages in channel {CHANNEL}"


def test_p_cleaner_robot_is_only_a_search(sim: Sim) -> None:
    boot_sim(sim)
    deal = scheduled_digest(sim)
    before = {message.id for message in sim.discord.messages if message.deleted}
    sim.say(ADMIN, "p cleaner robot", admin=True, channel=CHANNEL)
    assert kept_digests(sim, deal) == 1, "p cleaner robot deleted the digest"
    deleted = [
        message.text
        for message in sim.discord.messages
        if message.deleted and message.id not in before
    ]
    assert not deleted, f"p cleaner robot deleted messages: {deleted}"


class _FakeCommand:
    def __init__(self, name: str) -> None:
        self.name = name


class _FakeResponse:
    def __init__(self) -> None:
        self.sent: list[tuple[str, bool]] = []

    def is_done(self) -> bool:
        return False

    async def send_message(self, content: str, *, ephemeral: bool = False) -> None:
        self.sent.append((content, ephemeral))


class _FakeFollowup:
    async def send(self, content: str, *, ephemeral: bool = False) -> None:
        raise AssertionError("followup was used before the response")


class _FakeInteraction:
    def __init__(self, command: str) -> None:
        self.command = _FakeCommand(command)
        self.response = _FakeResponse()
        self.followup = _FakeFollowup()


def test_unexpected_command_error_is_logged_and_reported(sim: Sim) -> None:
    interaction = _FakeInteraction("flynow")
    mark = len(sim.logs)
    logger = logging.getLogger("PepperBot.PermissionsTest")
    error = app_commands.AppCommandError("boom")
    asyncio.run(
        answer_command_error(cast(discord.Interaction, interaction), error, logger)
    )
    records = sim.logged(logging.ERROR, since=mark)
    assert len(records) == 1, f"logged records were {[r.getMessage() for r in records]}"
    assert "flynow" in records[0].getMessage(), (
        f"the error does not name the command: {records[0].getMessage()}"
    )
    assert records[0].exc_info is not None, "the error was logged without a traceback"
    assert interaction.response.sent == [("⚠️ Nieoczekiwany błąd.", True)], (
        f"the person got {interaction.response.sent}"
    )


@pytest.mark.parametrize(
    ("error", "answer"),
    [
        pytest.param(
            app_commands.MissingPermissions(["administrator"]),
            "❌ Admin permission required.",
            id="refused",
        ),
        pytest.param(
            app_commands.AppCommandError("boom"),
            "⚠️ Unexpected error.",
            id="unexpected",
        ),
    ],
)
def test_english_command_error_is_answered(
    sim: Sim, error: app_commands.AppCommandError, answer: str
) -> None:
    interaction = _FakeInteraction("category pause")
    mark = len(sim.logs)
    logger = logging.getLogger("PepperBot.PermissionsTest")
    asyncio.run(
        answer_command_error(
            cast(discord.Interaction, interaction), error, logger, english=True
        )
    )
    assert interaction.response.sent == [(answer, True)], (
        f"the person got {interaction.response.sent}"
    )
    records = sim.logged(logging.ERROR, since=mark)
    if isinstance(error, app_commands.MissingPermissions):
        assert not records, f"the refusal logged {[r.getMessage() for r in records]}"
    else:
        assert len(records) == 1, f"logged records were {[r.getMessage() for r in records]}"
        assert records[0].exc_info is not None, "the error was logged without a traceback"
