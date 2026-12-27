from __future__ import annotations

import asyncio
import os
import select
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, cast

import aiosqlite
import pytest
from support.discord_api import OWNER_USER_ID
from support.pepper import Deal
from support.sim import Sim
from support.steps import add_schedule, watch

from utils.shutdown import finish

SLUG = "podzespoly-komputerowe"
CHANNEL = 1001
USER = 2
DAY = "2027-01-12"


def rows(sim: Sim, recipient: str) -> list[tuple[Any, ...]]:
    return sim.sql(
        "SELECT thread_id, state, message_id FROM deliveries "
        "WHERE recipient = ? ORDER BY thread_id",
        recipient,
    )


def slow_send(sim: Sim, entered: asyncio.Event, delay: float | None) -> None:
    original = sim.discord._send_request

    async def send_request(
        channel_id: int, body: Any, kind: str, user_id: int | None
    ) -> tuple[int, Any]:
        entered.set()
        if delay is None:
            await asyncio.get_running_loop().create_future()
        else:
            await asyncio.sleep(delay)
        return await original(channel_id, body, kind, user_id)

    sim.monkeypatch.setattr(sim.discord, "_send_request", send_request)


def slow_accept(sim: Sim, entered: asyncio.Event, delay: float) -> None:
    original = sim.discord._send_request

    async def send_request(
        channel_id: int, body: Any, kind: str, user_id: int | None
    ) -> tuple[int, Any]:
        result: tuple[int, Any] = await original(channel_id, body, kind, user_id)
        entered.set()
        await asyncio.sleep(delay)
        return result

    sim.monkeypatch.setattr(sim.discord, "_send_request", send_request)


def drop_title(item: dict[str, Any]) -> dict[str, Any]:
    item.pop("title", None)
    return item


def count_sqlite_stop_wait(sim: Sim) -> None:
    original = aiosqlite.core.Connection._stop_running
    clock = sim._clock

    def stop_running(conn: Any) -> asyncio.Future[Any]:
        if clock is None:
            return cast(asyncio.Future[Any], original(conn))
        # the fake loop only blocks for thread work it knows about
        clock.busy.count += 1
        future = cast(asyncio.Future[Any], original(conn))

        def done(_: asyncio.Future[Any]) -> None:
            clock.busy.count -= 1

        future.add_done_callback(done)
        return future

    sim.monkeypatch.setattr(aiosqlite.core.Connection, "_stop_running", stop_running)


def prepare_close(sim: Sim) -> None:
    # the fake websocket has no open flag that Client.close reads
    sim.bot.ws.open = False
    count_sqlite_stop_wait(sim)


def close_after_send_begins(
    sim: Sim, entered: asyncio.Event, timeout: float = 7200.0
) -> float:
    prepare_close(sim)

    async def run(bot: Any) -> float:
        async def close() -> float:
            await entered.wait()
            started = asyncio.get_running_loop().time()
            await bot.close()
            return asyncio.get_running_loop().time() - started

        task = asyncio.create_task(close())
        return cast(float, await asyncio.wait_for(task, timeout))

    return cast(float, sim.call(run))


def close_elapsed(sim: Sim) -> float:
    prepare_close(sim)

    async def run(bot: Any) -> float:
        started = asyncio.get_running_loop().time()
        await bot.close()
        return asyncio.get_running_loop().time() - started

    return cast(float, sim.call(run))


def alert_setup(sim: Sim) -> None:
    sim.env["FLIGHT_CHANNEL_ID"] = "1002"
    sim.boot(f"{DAY} 10:00")
    watch(sim, "ryzen", user=USER)
    sim.site.add(
        Deal(1400001, "Procesor Ryzen 7", published=f"{DAY} 09:00", groups=(SLUG,))
    )


def digest_setup(sim: Sim) -> Deal:
    sim.env["FLIGHT_CHANNEL_ID"] = "1002"
    sim.boot(f"{DAY} 08:30")
    deal = Deal(1400001, "Okazja 1", published=f"{DAY} 07:00", groups=(SLUG,))
    sim.site.add(deal)
    add_schedule(sim, f"{SLUG} daily 09:00 <#{CHANNEL}>")
    return deal


def test_finish_waits_for_a_task_that_ends_in_time(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")

    async def run(bot: Any) -> tuple[bool, float]:
        started = asyncio.get_running_loop().time()

        async def ends_later() -> None:
            await asyncio.sleep(1)

        task = asyncio.create_task(ends_later())
        await finish([task], 5.0)
        return task.done(), asyncio.get_running_loop().time() - started

    done, elapsed = sim.call(run)
    assert done is True, "finish did not wait for the task that ended in time"
    assert elapsed < 5.0, f"finish waited {elapsed:.2f}s for a task ending after 1s"


def test_finish_cancels_a_task_after_the_limit(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")

    async def run(bot: Any) -> tuple[bool, float]:
        started = asyncio.get_running_loop().time()

        async def never_ends() -> None:
            await asyncio.sleep(60)

        task = asyncio.create_task(never_ends())
        await finish([task], 5.0)
        return task.cancelled(), asyncio.get_running_loop().time() - started

    cancelled, elapsed = sim.call(run)
    assert cancelled is True, "finish did not cancel the task that outlived the limit"
    assert 5.0 <= elapsed < 8.0, f"finish took {elapsed:.2f}s with a 5s limit"


def test_finish_with_no_tasks_returns_at_once(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")

    async def run(bot: Any) -> float:
        started = asyncio.get_running_loop().time()
        await finish([], 10.0)
        return asyncio.get_running_loop().time() - started

    elapsed = sim.call(run)
    assert elapsed == 0.0, f"finish([]) took {elapsed:.3f}s"


def test_close_while_a_dm_is_sent_marks_the_row_sent(sim: Sim) -> None:
    alert_setup(sim)
    entered = asyncio.Event()
    slow_send(sim, entered, 3.0)
    mark = len(sim.logs)
    elapsed = close_after_send_begins(sim, entered)
    assert elapsed >= 3.0, f"close returned after {elapsed:.2f}s, before the send ended"
    stored = rows(sim, f"user:{USER}")
    assert len(stored) == 1, f"stored {len(stored)} rows, expected 1"
    assert stored[0][1] == "sent", f"row state was {stored[0][1]!r}, expected 'sent'"
    sent = sim.discord.sent(user=USER)
    assert len(sent) == 1, f"the user received {len(sent)} messages, expected 1"
    assert stored[0][2] == sent[0].id, (
        f"row message_id was {stored[0][2]}, expected {sent[0].id}"
    )
    errors = [record.getMessage() for record in sim.logged("ERROR", since=mark)]
    assert not errors, f"close logged errors: {errors}"


def test_close_while_a_dm_hangs_leaves_the_row_sending(sim: Sim) -> None:
    alert_setup(sim)
    entered = asyncio.Event()
    slow_send(sim, entered, None)
    elapsed = close_after_send_begins(sim, entered)
    assert 9.0 <= elapsed < 15.0, f"close took {elapsed:.2f}s of simulated time"
    stored = rows(sim, f"user:{USER}")
    assert len(stored) == 1, f"stored {len(stored)} rows, expected 1"
    assert stored[0][1] == "sending", f"row state was {stored[0][1]!r}, expected 'sending'"
    assert not sim.discord.sent(user=USER), "the hanging send created a message"


def test_close_between_digest_ticks_takes_under_a_second(sim: Sim) -> None:
    deal = digest_setup(sim)
    sim.run_until(f"{DAY} 09:00:30")
    assert len(sim.discord.delivered(deal, channel=CHANNEL)) == 1, (
        "the scheduled digest had not run before the close"
    )
    elapsed = close_elapsed(sim)
    assert elapsed < 1.0, f"close took {elapsed:.3f}s between digest ticks"


def test_close_during_a_digest_send_marks_the_row_sent(sim: Sim) -> None:
    deal = digest_setup(sim)
    entered = asyncio.Event()
    slow_send(sim, entered, 3.0)
    elapsed = close_after_send_begins(sim, entered)
    assert elapsed >= 3.0, f"close returned after {elapsed:.2f}s, before the digest sent"
    stored = rows(sim, "category:1")
    assert len(stored) == 1, f"stored {len(stored)} rows, expected 1"
    assert stored[0][0] == deal.id, f"row is for deal {stored[0][0]}, expected {deal.id}"
    assert stored[0][1] == "sent", f"row state was {stored[0][1]!r}, expected 'sent'"
    sent = sim.discord.delivered(deal, channel=CHANNEL)
    assert len(sent) == 1, f"the digest arrived in {len(sent)} messages, expected 1"
    assert stored[0][2] == sent[0].id, (
        f"row message_id was {stored[0][2]}, expected {sent[0].id}"
    )


def test_close_while_a_notice_is_accepted_does_not_repeat_it(sim: Sim) -> None:
    sim.env["FLIGHT_CHANNEL_ID"] = "9999"
    sim.site.feed_filters.append(drop_title)
    sim.boot(f"{DAY} 10:00")
    entered = asyncio.Event()
    slow_accept(sim, entered, 1.5)
    elapsed = close_after_send_begins(sim, entered)
    assert elapsed >= 1.5, (
        f"close returned after {elapsed:.2f}s, before the notice was accepted"
    )
    sent = sim.discord.sent(user=OWNER_USER_ID)
    assert len(sent) == 1, (
        f"the owner received {len(sent)} messages before close, expected the start only"
    )
    sim.kill()
    sim.boot(f"{DAY} 10:30")
    sim.run_for(minutes=5)
    after = sim.discord.sent(user=OWNER_USER_ID)
    assert len(after) == 1, (
        f"after the next boot the owner had {len(after)} start messages:"
        f" {[message.text[:80] for message in after]}"
    )


def test_closing_the_simulated_bot_lets_the_fixture_clean_up(sim: Sim) -> None:
    sim.boot(f"{DAY} 10:00")
    prepare_close(sim)
    sim.call(lambda bot: bot.close())
    sim.close()
    assert sim.faults == [], f"harness faults after close: {sim.faults}"


SIGTERM_SCRIPT = """
import asyncio
import sys

import discord

import bot as bot_module


async def start(self, token, *, reconnect=True):
    print("started", flush=True)
    await asyncio.Future()


discord.Client.start = start

original_close = bot_module.PepperBot.close


async def close(self):
    await asyncio.sleep(0.3)
    print("closed", flush=True)
    await original_close(self)


bot_module.PepperBot.close = close
bot_module.main()
print("returned", flush=True)
sys.stdin.read()
"""

FATAL_CLOSE_SCRIPT = """
import asyncio

import discord
from discord.ext import commands

import bot as bot_module


class SlowUnload(commands.Cog):
    async def cog_unload(self):
        print("unloading", flush=True)
        await asyncio.sleep(0.6)
        print("unloaded", flush=True)


async def start(self, token, *, reconnect=True):
    await self.db.init()
    await self.add_cog(SlowUnload())
    raise RuntimeError("fatal")


discord.Client.start = start

original_close = bot_module.PepperBot.close


async def close(self):
    await original_close(self)
    print("db closed", flush=True)


bot_module.PepperBot.close = close
bot_module.main()
"""


def read_until(stream: Any, needle: str, deadline: float, seen: list[str]) -> str:
    fd = stream.fileno()
    for _ in range(200):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        ready, _, _ = select.select([fd], [], [], min(remaining, 0.5))
        if not ready:
            continue
        chunk = os.read(fd, 4096)
        if not chunk:
            break
        seen.append(chunk.decode("utf-8", "replace"))
        if needle in "".join(seen):
            return "".join(seen)
    pytest.fail(f"no {needle!r} within the timeout; output was {''.join(seen)!r}")


class ScriptRun:
    def __init__(self, tmp_path: Path, script: str) -> None:
        root = Path(__file__).resolve().parents[1]
        env = os.environ.copy()
        env["DISCORD_BOT_TOKEN"] = "x"  # noqa: S105
        env["PYTHONPATH"] = str(root)
        self.deadline = time.monotonic() + 20.0
        self.seen: list[str] = []
        self.proc = subprocess.Popen(  # noqa: S603
            [sys.executable, "-c", script],
            cwd=tmp_path,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        if self.proc.stdout is None:
            pytest.fail("the subprocess has no output pipe")
        self.stream: Any = self.proc.stdout

    def expect(self, needle: str) -> str:
        return read_until(self.stream, needle, self.deadline, self.seen)

    def sigterm(self) -> None:
        self.proc.send_signal(signal.SIGTERM)

    def close_stdin(self) -> None:
        if self.proc.stdin is not None and not self.proc.stdin.closed:
            self.proc.stdin.close()

    def exit_code(self) -> int:
        try:
            self.proc.wait(timeout=max(0.1, self.deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            pytest.fail(f"the process did not exit; output was {''.join(self.seen)!r}")
        self.seen.append(self.stream.read().decode("utf-8", "replace"))
        return self.proc.returncode

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()
        self.close_stdin()
        if not self.stream.closed:
            self.stream.close()

    def output(self) -> str:
        return "".join(self.seen)


def test_sigterm_twice_closes_the_bot_and_exits_zero(tmp_path: Path) -> None:
    run = ScriptRun(tmp_path, SIGTERM_SCRIPT)
    try:
        run.expect("started")
        run.sigterm()
        time.sleep(0.1)
        run.sigterm()
        run.close_stdin()
        code = run.exit_code()
    finally:
        run.close()
    output = run.output()
    assert "closed" in output, f"the bot did not print closed; output was {output!r}"
    assert code == 0, f"the process exited with {code}; output was {output!r}"


def test_sigterm_after_main_returns_exits_zero(tmp_path: Path) -> None:
    run = ScriptRun(tmp_path, SIGTERM_SCRIPT)
    try:
        run.expect("started")
        run.sigterm()
        run.expect("returned")
        run.sigterm()
        run.close_stdin()
        code = run.exit_code()
    finally:
        run.close()
    output = run.output()
    assert code == 0, f"the process exited with {code}; output was {output!r}"


def test_sigterm_during_a_fatal_close_lets_it_finish(tmp_path: Path) -> None:
    run = ScriptRun(tmp_path, FATAL_CLOSE_SCRIPT)
    try:
        run.expect("unloading")
        run.sigterm()
        run.close_stdin()
        code = run.exit_code()
    finally:
        run.close()
    output = run.output()
    assert "unloaded" in output, f"the cog unload was cut off; output was {output!r}"
    assert "db closed" in output, f"the database stayed open; output was {output!r}"
    assert code == 0, f"the process exited with {code}; output was {output!r}"
