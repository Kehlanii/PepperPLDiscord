from __future__ import annotations

import logging
import os
import sqlite3
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import aiosqlite

logger = logging.getLogger("PepperBot.Migrations")

FOLDER = Path(os.path.abspath(__file__)).parent.parent / "migrations"


@dataclass(frozen=True)
class Migration:
    version: int
    file: str
    rewrites_data: bool = False


MIGRATIONS: tuple[Migration, ...] = (
    Migration(1, "001_baseline.sql"),
    Migration(2, "002_source.sql"),
)


async def migrate(
    conn: aiosqlite.Connection,
    db_path: str,
    migrations: Sequence[Migration] = MIGRATIONS,
    folder: Path = FOLDER,
) -> None:
    async with conn.execute("PRAGMA user_version") as cur:
        row = await cur.fetchone()
    current = int(row[0]) if row else 0
    latest = max((migration.version for migration in migrations), default=0)
    if current > latest:
        logger.warning(
            "Database version %d is newer than the bot's %d; leaving it alone",
            current,
            latest,
        )
        return
    pending = sorted(
        (migration for migration in migrations if migration.version > current),
        key=lambda migration: migration.version,
    )
    if not pending:
        return
    had_tables = await _has_tables(conn)
    backed_up = False
    for migration in pending:
        if migration.rewrites_data and not backed_up and had_tables:
            await _backup(conn, db_path, migration.version)
            backed_up = True
        await _apply(conn, folder / migration.file, migration.version)
        logger.info("Applied migration %d: %s", migration.version, migration.file)


async def _has_tables(conn: aiosqlite.Connection) -> bool:
    async with conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
    ) as cur:
        return await cur.fetchone() is not None


async def _apply(conn: aiosqlite.Connection, path: Path, version: int) -> None:
    sql = path.read_text("utf-8")
    script = f"BEGIN IMMEDIATE;\n{sql}\nPRAGMA user_version = {version};\nCOMMIT;"
    try:
        await conn.executescript(script)
    except Exception:
        if conn.in_transaction:
            await conn.rollback()
        raise
    if conn.in_transaction:
        await conn.rollback()
        raise RuntimeError(f"migration {path.name} left a transaction open")
    async with conn.execute("PRAGMA user_version") as cur:
        row = await cur.fetchone()
    current = int(row[0]) if row else 0
    if current != version:
        raise RuntimeError(
            f"migration {path.name} left user_version at {current}, expected {version}"
        )


async def _backup(conn: aiosqlite.Connection, db_path: str, version: int) -> None:
    path = Path(db_path)
    target = path.with_name(f"{path.stem}.before-v{version}{path.suffix}")
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f"{target.name}.", suffix=".tmp")
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        raw = sqlite3.connect(tmp, check_same_thread=False)
        try:
            await conn.backup(raw)
        finally:
            raw.close()
        os.chmod(tmp, 0o600)
        os.replace(tmp, target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
