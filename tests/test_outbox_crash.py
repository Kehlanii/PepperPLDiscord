from __future__ import annotations

import asyncio
import datetime
import sys
from typing import Any, cast

import aiosqlite
import discord
import pytest
from support.sim import Sim

DAY = "2027-01-12"
START = f"{DAY} 10:00"
CHANNEL = 1001
USER = 2
DIGEST = "category:1"
DIGEST_DEALS = [1400001 + index for index in range(12)]
PERSON_DEALS = [1400101, 1400102]
N = 70


def outbox_module() -> Any:
    return cast(Any, sys.modules["utils.outbox"])


def make_deals(thread_ids: list[int]) -> list[Any]:
    deal_class = cast(Any, sys.modules["utils.deal"]).Deal
    posted = datetime.datetime(2027, 1, 12, 9, 0, tzinfo=datetime.timezone.utc)
    return [
        deal_class(
            thread_id,
            f"Okazja {thread_id}",
            f"https://www.pepper.pl/promocje/okazja-{thread_id}",
            posted,
        )
        for thread_id in thread_ids
    ]


def render(deals: list[Any]) -> discord.Embed:
    embed = discord.Embed(title="Okazje")
    for deal in deals:
        embed.add_field(name=deal.title, value=deal.link, inline=False)
    return embed


class Stepper:
    def __init__(self, sim: Sim) -> None:
        self.sim = sim
        self.count = 0
        self.crash_at: int | None = None
        self.mode = "before"
        self.task: asyncio.Task[Any] | None = None

    def start(self, crash_at: int | None, mode: str) -> None:
        self.count = 0
        self.crash_at = crash_at
        self.mode = mode
        self.task = asyncio.current_task()

    def idle(self) -> None:
        self.task = None

    def _mine(self) -> bool:
        return self.task is not None and asyncio.current_task() is self.task

    async def before(self) -> None:
        if not self._mine():
            return
        self.count += 1
        if self.mode == "before" and self.count == self.crash_at:
            await self._die()

    async def after(self) -> None:
        if not self._mine():
            return
        if self.mode == "after" and self.count == self.crash_at:
            await self._die()

    async def _die(self) -> None:
        self.sim.crash()
        await asyncio.get_running_loop().create_future()


def install(sim: Sim) -> Stepper:
    stepper = Stepper(sim)
    execute = aiosqlite.core.Connection._execute
    dispatch = sim.discord.dispatch

    async def tracked_execute(conn: Any, *args: Any, **kwargs: Any) -> Any:
        await stepper.before()
        cursor = await execute(conn, *args, **kwargs)
        await stepper.after()
        return cursor

    def posting_message(method: str, url: Any) -> bool:
        return method == "POST" and "/channels/" in url.path and url.path.endswith("/messages")

    async def tracked_dispatch(method: str, url: Any, body: Any) -> tuple[int, Any]:
        posted = posting_message(method, url)
        if posted:
            await stepper.before()
        result = await dispatch(method, url, body)
        if posted:
            await stepper.after()
        return result

    sim.monkeypatch.setattr(aiosqlite.core.Connection, "_execute", tracked_execute)
    sim.monkeypatch.setattr(sim.discord, "dispatch", tracked_dispatch)
    return stepper


async def play(bot: Any) -> None:
    module = outbox_module()
    channel_recipient = module.digest(DIGEST, CHANNEL)
    person_recipient = module.person(USER)
    await bot.outbox.offer(channel_recipient, make_deals(DIGEST_DEALS))
    await bot.outbox.flush(channel_recipient, render)
    await bot.outbox.offer(person_recipient, make_deals(PERSON_DEALS))
    await bot.outbox.flush(person_recipient, render)


def run_scenario(
    sim: Sim, stepper: Stepper, *, crash_at: int | None = None, mode: str = "before"
) -> None:
    async def run(bot: Any) -> None:
        stepper.start(crash_at, mode)
        await play(bot)

    try:
        sim.call(run)
    finally:
        stepper.idle()


def check_delivered(sim: Sim) -> None:
    for recipient, deals, kwargs in (
        (DIGEST, DIGEST_DEALS, {"channel": CHANNEL}),
        (f"user:{USER}", PERSON_DEALS, {"user": USER}),
    ):
        stored = sim.sql(
            "SELECT thread_id, state, message_id FROM deliveries WHERE recipient = ?",
            recipient,
        )
        by_id = {row[0]: (row[1], row[2]) for row in stored}
        for thread_id in deals:
            shown = sim.discord.delivered(thread_id, **kwargs)
            assert len(shown) == 1, (
                f"deal {thread_id} for {recipient} appears in {len(shown)} messages, expected 1"
            )
            state, message_id = by_id.get(thread_id, (None, None))
            assert state == "sent", (
                f"deal {thread_id} for {recipient} has row state {state!r}, expected 'sent'"
            )
            assert message_id == shown[0].id, (
                f"deal {thread_id} for {recipient} stored message {message_id}, "
                f"shown in {shown[0].id}"
            )


def test_scenario_takes_at_least_fifteen_steps(sim: Sim) -> None:
    sim.boot(START)
    stepper = install(sim)
    run_scenario(sim, stepper)
    assert 15 <= stepper.count <= N, (
        f"the scenario took {stepper.count} steps, expected between 15 and {N}"
    )
    check_delivered(sim)


@pytest.mark.parametrize("mode", ["before", "after"])
@pytest.mark.parametrize("k", range(1, N + 1))
def test_crash_at_every_step_delivers_each_deal_once(sim: Sim, k: int, mode: str) -> None:
    sim.boot(START)
    stepper = install(sim)
    run_scenario(sim, stepper, crash_at=k, mode=mode)
    sim.boot(sim.now + datetime.timedelta(minutes=60))
    run_scenario(sim, stepper)
    sim.boot(sim.now + datetime.timedelta(minutes=60))
    run_scenario(sim, stepper)
    check_delivered(sim)


@pytest.mark.parametrize("mode", ["before", "after"])
@pytest.mark.parametrize("k", range(1, 61))
def test_second_crash_while_recovering_delivers_each_deal_once(
    sim: Sim, k: int, mode: str
) -> None:
    sim.boot(START)
    stepper = install(sim)
    sim.discord.crash_on_send(accepted=mode == "after", after=1)
    run_scenario(sim, stepper)
    assert not sim.alive, "the process survived the crash on the second message"
    for crash_at in (k, None, None):
        sim.boot(sim.now + datetime.timedelta(minutes=60))
        run_scenario(sim, stepper, crash_at=crash_at, mode=mode)
    check_delivered(sim)
