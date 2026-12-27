from __future__ import annotations

import asyncio
from collections.abc import Iterable
from typing import Any

from discord.ext import tasks

LET_END = 10.0
_CANCEL_WAIT = 2.0


async def finish(tasks: Iterable[asyncio.Task[Any]], seconds: float) -> None:
    pending = {task for task in tasks if not task.done()}
    if not pending:
        return
    _, still = await asyncio.wait(pending, timeout=seconds)
    for task in still:
        task.cancel()
    if still:
        await asyncio.wait(still, timeout=_CANCEL_WAIT)


async def end_loop(loop: tasks.Loop[Any], working: bool) -> None:
    task = loop.get_task()
    if task is None or task.done():
        return
    if working:
        loop.stop()
        await finish([task], LET_END)
    else:
        loop.cancel()
        await finish([task], 0.0)
