from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

import pytest

from utils.db import Database

USER_A = 42
USER_B = 43
QUERY = "laptop"

INSERT_ALERT = "INSERT INTO alerts (user_id, query) VALUES (?, ?)"


def alert_rows(path: Path) -> list[tuple[int, str]]:
    conn = sqlite3.connect(path)
    try:
        rows = conn.execute("SELECT user_id, query FROM alerts ORDER BY user_id").fetchall()
    finally:
        conn.close()
    return [(int(user_id), str(query)) for user_id, query in rows]


def test_rollback_of_a_failing_transaction_keeps_a_later_write(tmp_path: Path) -> None:
    path = tmp_path / "pepperbot.db"

    async def scenario() -> None:
        database = Database(str(path))
        await database.init()
        try:
            entered = asyncio.Event()
            release = asyncio.Event()
            written = asyncio.Event()

            async def failing() -> None:
                async with database.transaction():
                    await database.conn.execute(INSERT_ALERT, (USER_A, QUERY))
                    entered.set()
                    await release.wait()
                    raise RuntimeError("boom")

            async def writer() -> None:
                await entered.wait()
                await database.add_alert(USER_B, QUERY)
                written.set()

            first = asyncio.create_task(failing())
            second = asyncio.create_task(writer())
            await entered.wait()
            for _ in range(20):
                await asyncio.sleep(0)
            async with database.conn.execute("SELECT user_id FROM alerts") as cur:
                seen = [int(row[0]) for row in await cur.fetchall()]
            assert not written.is_set(), "the waiting writer finished while the lock was held"
            assert seen == [USER_A], f"connection saw {seen}, expected only the open insert"
            release.set()
            with pytest.raises(RuntimeError, match="boom"):
                await first
            await second
        finally:
            await database.close()

    asyncio.run(scenario())
    rows = alert_rows(path)
    assert rows == [(USER_B, QUERY)], f"committed alerts were {rows}"


def test_rollback_of_a_failing_writer_keeps_committed_rows(tmp_path: Path) -> None:
    path = tmp_path / "pepperbot.db"

    async def scenario() -> None:
        database = Database(str(path))
        await database.init()
        try:
            entered = asyncio.Event()
            release = asyncio.Event()
            failed = asyncio.Event()

            async def committing() -> None:
                async with database.transaction():
                    await database.conn.execute(INSERT_ALERT, (USER_A, QUERY))
                    entered.set()
                    await release.wait()

            async def broken_write() -> None:
                async with database.transaction():
                    await database.conn.execute(INSERT_ALERT, (USER_B, QUERY))
                    raise RuntimeError("boom")

            async def failing() -> None:
                await entered.wait()
                with pytest.raises(RuntimeError, match="boom"):
                    await broken_write()
                failed.set()

            first = asyncio.create_task(committing())
            second = asyncio.create_task(failing())
            await entered.wait()
            for _ in range(20):
                await asyncio.sleep(0)
            assert not failed.is_set(), "the failing writer ran while the lock was held"
            release.set()
            await first
            await second
        finally:
            await database.close()

    asyncio.run(scenario())
    rows = alert_rows(path)
    assert rows == [(USER_A, QUERY)], f"committed alerts were {rows}"


def test_cancelled_transaction_rolls_back_and_releases_the_lock(tmp_path: Path) -> None:
    path = tmp_path / "pepperbot.db"

    async def scenario() -> None:
        database = Database(str(path))
        await database.init()
        try:
            entered = asyncio.Event()

            async def cancelling() -> None:
                async with database.transaction():
                    await database.conn.execute(INSERT_ALERT, (USER_A, QUERY))
                    entered.set()
                    await asyncio.Event().wait()

            task = asyncio.create_task(cancelling())
            await entered.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            added = await asyncio.wait_for(database.add_alert(USER_B, QUERY), timeout=5)
            assert added is True, f"add_alert after the cancellation returned {added!r}"
        finally:
            await database.close()

    asyncio.run(scenario())
    rows = alert_rows(path)
    assert rows == [(USER_B, QUERY)], f"committed alerts were {rows}"


@pytest.mark.parametrize("words", [None, "ryzen, -laptop"])
def test_category_config_stores_the_words(tmp_path: Path, words: str | None) -> None:
    async def scenario() -> None:
        database = Database(str(tmp_path / "pepperbot.db"))
        await database.init()
        try:
            await database.add_category_config(7, "gry", 1001, "daily", "09:00", words=words)
            row = await database.get_category_by_slug(7, "gry")
        finally:
            await database.close()
        assert row is not None, "the category was not stored"
        assert row["words"] == words, f"words were {row['words']!r}, expected {words!r}"

    asyncio.run(scenario())
