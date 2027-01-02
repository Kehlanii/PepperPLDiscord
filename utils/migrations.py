from __future__ import annotations

import glob
import logging
import os
import sqlite3
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiosqlite

from .source_parsers import thread_id_from_url

logger = logging.getLogger("PepperBot.Migrations")

FOLDER = Path(os.path.abspath(__file__)).parent.parent / "migrations"

OUTBOX_REPORT = """
WITH counts AS (
    SELECT
        (SELECT COUNT(*) FROM sent_deals) AS sent_rows,
        (SELECT COUNT(*) FROM sent_deals WHERE thread_id_of(deal_id) IS NULL) AS sent_unreadable,
        (SELECT COUNT(*) FROM deliveries
            WHERE recipient = 'flights' AND deal IS NULL) AS sent_carried,
        (SELECT COUNT(*) FROM alert_history) AS alert_rows,
        (SELECT COUNT(*) FROM alert_history
            LEFT JOIN alerts ON alerts.id = alert_history.alert_id
            WHERE alerts.id IS NULL) AS alert_left,
        (SELECT COUNT(*) FROM alert_history
            JOIN alerts ON alerts.id = alert_history.alert_id
            WHERE thread_id_of(alert_history.deal_id) IS NULL) AS alert_unreadable,
        (SELECT COUNT(*) FROM deliveries
            WHERE recipient LIKE 'user:%' AND deal IS NULL) AS alert_carried,
        (SELECT COUNT(*) FROM category_sent_deals) AS category_rows,
        (SELECT COUNT(*) FROM category_sent_deals
            LEFT JOIN category_configs ON category_configs.id = category_sent_deals.category_id
            WHERE category_configs.id IS NULL) AS category_left,
        (SELECT COUNT(*) FROM category_sent_deals
            JOIN category_configs ON category_configs.id = category_sent_deals.category_id
            WHERE thread_id_of(category_sent_deals.deal_id) IS NULL) AS category_unreadable,
        (SELECT COUNT(*) FROM deliveries
            WHERE recipient LIKE 'category:%' AND deal IS NULL) AS category_carried
)
SELECT line FROM (
    SELECT 1 AS n, printf(
        'sent_deals: %d rows, %d carried over, %d merged, %d unreadable',
        sent_rows,
        sent_carried,
        sent_rows - sent_unreadable - sent_carried,
        sent_unreadable
    ) AS line FROM counts
    UNION ALL
    SELECT 2 AS n, printf(
        'alert_history: %d rows, %d carried over, %d merged,'
        || ' %d of deleted alerts left behind, %d unreadable',
        alert_rows,
        alert_carried,
        alert_rows - alert_left - alert_unreadable - alert_carried,
        alert_left,
        alert_unreadable
    ) AS line FROM counts
    UNION ALL
    SELECT 3 AS n, printf(
        'category_sent_deals: %d rows, %d carried over, %d merged,'
        || ' %d of deleted digests left behind, %d unreadable',
        category_rows,
        category_carried,
        category_rows - category_left - category_unreadable - category_carried,
        category_left,
        category_unreadable
    ) AS line FROM counts
) ORDER BY n
"""


@dataclass(frozen=True)
class Migration:
    version: int
    file: str
    rewrites_data: bool = False
    report: str | None = None


MIGRATIONS: tuple[Migration, ...] = (
    Migration(1, "001_baseline.sql"),
    Migration(2, "002_source.sql"),
    Migration(3, "003_outbox.sql", rewrites_data=True, report=OUTBOX_REPORT),
    Migration(4, "004_timetable.sql"),
    Migration(5, "005_digest_words.sql"),
    Migration(6, "006_notices.sql"),
    Migration(7, "007_group_feeds.sql"),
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
    await conn.create_function("thread_id_of", 1, _thread_id_of, deterministic=True)
    rewrite = next((migration.version for migration in pending if migration.rewrites_data), None)
    if rewrite is not None and await _has_tables(conn):
        await _backup(conn, db_path, rewrite)
    for migration in pending:
        await _apply(conn, folder / migration.file, migration.version)
        logger.info("Applied migration %d: %s", migration.version, migration.file)
        if migration.report is not None:
            await _report(conn, migration.version, migration.report)


def _thread_id_of(value: Any) -> int | None:
    if not isinstance(value, str):
        return None
    try:
        return thread_id_from_url(value)
    except Exception:
        return None


async def _report(conn: aiosqlite.Connection, version: int, query: str) -> None:
    try:
        async with conn.execute(query) as cur:
            rows = await cur.fetchall()
    except Exception as exc:
        logger.warning("migration %d: report failed: %s", version, exc)
        return
    for row in rows:
        logger.info("migration %d: %s", version, row[0])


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
    # a death during an earlier backup leaves these behind
    for stale in path.parent.glob(f"{glob.escape(target.name)}.*.tmp*"):
        stale.unlink(missing_ok=True)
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
