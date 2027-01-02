from __future__ import annotations

import asyncio
import logging
import sqlite3
import stat
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import aiosqlite
import pytest

import utils.db as db_module
from utils.db import Database
from utils.migrations import FOLDER, MIGRATIONS, Migration, migrate

OLD_SCHEMA = """
CREATE TABLE IF NOT EXISTS sent_deals (
    deal_id TEXT PRIMARY KEY,
    sent_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    query TEXT NOT NULL,
    max_price REAL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(user_id, query)
);

CREATE TABLE IF NOT EXISTS alert_history (
    alert_id INTEGER,
    deal_id TEXT,
    seen_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(alert_id) REFERENCES alerts(id) ON DELETE CASCADE,
    PRIMARY KEY(alert_id, deal_id)
);

CREATE INDEX IF NOT EXISTS idx_alerts_user_id ON alerts(user_id);
CREATE INDEX IF NOT EXISTS idx_alerts_query ON alerts(query);
CREATE INDEX IF NOT EXISTS idx_alert_history_lookup
    ON alert_history(alert_id, deal_id);
CREATE INDEX IF NOT EXISTS idx_sent_deals_sent_at ON sent_deals(sent_at);

CREATE TABLE IF NOT EXISTS category_configs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    slug TEXT NOT NULL,
    name TEXT,
    channel_id INTEGER NOT NULL,
    schedule_type TEXT NOT NULL CHECK(schedule_type IN ('daily', 'weekly', 'biweekly', 'monthly')),
    schedule_time TEXT NOT NULL,
    schedule_day TEXT,
    schedule_date INTEGER,
    status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active', 'paused', 'disabled')),
    min_temperature INTEGER DEFAULT 0,
    max_price REAL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    last_run TIMESTAMP,
    UNIQUE(guild_id, slug)
);

CREATE TABLE IF NOT EXISTS category_sent_deals (
    category_id INTEGER NOT NULL,
    deal_id TEXT NOT NULL,
    sent_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(category_id) REFERENCES category_configs(id) ON DELETE CASCADE,
    PRIMARY KEY(category_id, deal_id)
);

CREATE TABLE IF NOT EXISTS category_stats (
    category_id INTEGER NOT NULL,
    date DATE NOT NULL,
    deals_found INTEGER DEFAULT 0,
    deals_sent INTEGER DEFAULT 0,
    scrape_errors INTEGER DEFAULT 0,
    FOREIGN KEY(category_id) REFERENCES category_configs(id) ON DELETE CASCADE,
    PRIMARY KEY(category_id, date)
);

CREATE INDEX IF NOT EXISTS idx_category_guild_id ON category_configs(guild_id);
CREATE INDEX IF NOT EXISTS idx_category_status ON category_configs(status) WHERE status = 'active';
CREATE INDEX IF NOT EXISTS idx_category_guild_active ON category_configs(guild_id, status);
CREATE INDEX IF NOT EXISTS idx_category_slug ON category_configs(guild_id, slug);
CREATE INDEX IF NOT EXISTS idx_category_schedule
ON category_configs(status, schedule_type, schedule_time)
WHERE status = 'active';
CREATE INDEX IF NOT EXISTS idx_category_sent_lookup ON category_sent_deals(category_id, deal_id);
CREATE INDEX IF NOT EXISTS idx_category_sent_time ON category_sent_deals(sent_at);
CREATE INDEX IF NOT EXISTS idx_category_stats_date ON category_stats(category_id, date);
"""

OLD_TABLES = (
    "sent_deals",
    "alerts",
    "alert_history",
    "category_configs",
    "category_sent_deals",
    "category_stats",
)

ALL_TABLES = {
    *OLD_TABLES,
    "feed_deals",
    "source_state",
    "deliveries",
    "digest_runs",
    "notices",
    "group_feeds",
    "group_deals",
}


async def run_migrations(
    path: Path,
    migrations: Sequence[Migration] = MIGRATIONS,
    folder: Path = FOLDER,
) -> None:
    conn = await aiosqlite.connect(str(path))
    try:
        await migrate(conn, str(path), migrations, folder)
    finally:
        await conn.close()


def boot_database(path: Path) -> None:
    async def run() -> None:
        database = Database(str(path))
        await database.init()
        await database.close()

    asyncio.run(run())


def make_old_database(path: Path) -> None:
    conn = sqlite3.connect(path)
    try:
        conn.executescript(OLD_SCHEMA)
        conn.execute("CREATE INDEX idx_extra_legacy ON alerts(max_price)")
        conn.execute("INSERT INTO sent_deals (deal_id) VALUES ('deal-1')")
        conn.execute(
            "INSERT INTO alerts (id, user_id, query, max_price) VALUES (1, 42, 'laptop', 999.0)"
        )
        conn.execute("INSERT INTO alert_history (alert_id, deal_id) VALUES (1, 'deal-1')")
        conn.execute(
            "INSERT INTO category_configs"
            " (id, guild_id, slug, channel_id, schedule_type, schedule_time)"
            " VALUES (1, 7, 'gry', 1001, 'daily', '09:00')"
        )
        conn.execute("INSERT INTO category_sent_deals (category_id, deal_id) VALUES (1, 'deal-2')")
        conn.execute(
            "INSERT INTO category_stats (category_id, date, deals_found, deals_sent)"
            " VALUES (1, '2027-01-01', 5, 2)"
        )
        conn.commit()
    finally:
        conn.close()


def user_version(path: Path) -> int:
    conn = sqlite3.connect(path)
    try:
        row = conn.execute("PRAGMA user_version").fetchone()
        return int(row[0])
    finally:
        conn.close()


def table_names(path: Path) -> set[str]:
    conn = sqlite3.connect(path)
    try:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        return {row[0] for row in rows}
    finally:
        conn.close()


def rows_by_table(path: Path, tables: Sequence[str]) -> dict[str, list[tuple[Any, ...]]]:
    conn = sqlite3.connect(path)
    try:
        return {
            table: sorted(
                conn.execute(f"SELECT * FROM {table}").fetchall(), key=repr  # noqa: S608
            )
            for table in tables
        }
    finally:
        conn.close()


def schema_rows(path: Path) -> list[tuple[Any, ...]]:
    conn = sqlite3.connect(path)
    try:
        return conn.execute(
            "SELECT type, name, sql FROM sqlite_master ORDER BY type, name"
        ).fetchall()
    finally:
        conn.close()


def table_columns(path: Path) -> dict[str, list[tuple[Any, ...]]]:
    conn = sqlite3.connect(path)
    try:
        rows = conn.execute(
            'SELECT m.name, p.cid, p.name, p.type, p."notnull", p.dflt_value, p.pk'
            " FROM sqlite_master AS m"
            " JOIN pragma_table_info(m.name) AS p"
            " WHERE m.type = 'table' AND m.name NOT LIKE 'sqlite_%'"
            " ORDER BY m.name, p.cid"
        ).fetchall()
    finally:
        conn.close()
    grouped: dict[str, list[tuple[Any, ...]]] = {}
    for row in rows:
        grouped.setdefault(row[0], []).append(tuple(row[1:]))
    return grouped


def index_names(path: Path) -> set[str]:
    conn = sqlite3.connect(path)
    try:
        rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'").fetchall()
        return {row[0] for row in rows}
    finally:
        conn.close()


def backups(path: Path) -> list[Path]:
    return sorted(path.parent.glob(f"{path.stem}.before-v*{path.suffix}"))


def write_migration(folder: Path, name: str, sql: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(sql, "utf-8")


def test_new_database_reaches_the_newest_version_and_stays_put(tmp_path: Path) -> None:
    path = tmp_path / "pepperbot.db"
    boot_database(path)
    tables = table_names(path)
    assert tables == ALL_TABLES, f"tables were {sorted(tables)}"
    assert user_version(path) == 7, f"user_version was {user_version(path)}"
    before = schema_rows(path)
    asyncio.run(run_migrations(path))
    assert user_version(path) == 7, f"user_version was {user_version(path)} after a second run"
    assert schema_rows(path) == before, "schema changed on the second run"


def test_old_database_keeps_rows_and_unknown_index(tmp_path: Path) -> None:
    path = tmp_path / "pepperbot.db"
    make_old_database(path)
    old_rows = rows_by_table(path, OLD_TABLES)
    assert user_version(path) == 0, f"old database had version {user_version(path)}"
    boot_database(path)
    assert user_version(path) == 7, f"user_version was {user_version(path)}"
    remaining = rows_by_table(path, OLD_TABLES)
    # migration 5 adds the column words
    old_rows["category_configs"] = [(*row, None) for row in old_rows["category_configs"]]
    assert remaining == old_rows, f"rows changed from {old_rows} to {remaining}"
    assert "idx_extra_legacy" in index_names(path), "the extra index was dropped"


def test_new_and_migrated_databases_have_the_same_columns(tmp_path: Path) -> None:
    fresh = tmp_path / "fresh.db"
    boot_database(fresh)
    old = tmp_path / "old.db"
    make_old_database(old)
    boot_database(old)
    fresh_columns = table_columns(fresh)
    old_columns = table_columns(old)
    assert fresh_columns == old_columns, (
        f"fresh columns {fresh_columns} differ from migrated {old_columns}"
    )


def test_failing_migration_leaves_nothing_behind(tmp_path: Path) -> None:
    folder = tmp_path / "migrations"
    write_migration(folder, "001_first.sql", "CREATE TABLE first_step (id INTEGER PRIMARY KEY);\n")
    write_migration(
        folder,
        "002_broken.sql",
        "CREATE TABLE second_step (id INTEGER PRIMARY KEY);\nCREATE TABLE broken (;\n",
    )
    migrations = (Migration(1, "001_first.sql"), Migration(2, "002_broken.sql"))

    async def scenario() -> None:
        path = tmp_path / "pepperbot.db"
        conn = await aiosqlite.connect(str(path))
        try:
            with pytest.raises(sqlite3.Error):
                await migrate(conn, str(path), migrations, folder)
            async with conn.execute("PRAGMA user_version") as cur:
                row = await cur.fetchone()
            version = int(row[0]) if row else -1
            async with conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ) as cur:
                tables = {r[0] for r in await cur.fetchall()}
        finally:
            await conn.close()
        assert version == 1, f"user_version was {version}"
        assert tables == {"first_step"}, f"tables were {sorted(tables)}"

    asyncio.run(scenario())


def test_rewrite_backs_up_the_database_first(tmp_path: Path) -> None:
    folder = tmp_path / "migrations"
    write_migration(
        folder,
        "001_notes.sql",
        "CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT);\n",
    )
    write_migration(folder, "002_rewrite.sql", "DELETE FROM notes;\n")
    migrations = (
        Migration(1, "001_notes.sql"),
        Migration(2, "002_rewrite.sql", rewrites_data=True),
    )
    path = tmp_path / "pepperbot.db"
    asyncio.run(run_migrations(path, migrations[:1], folder))
    conn = sqlite3.connect(path)
    try:
        conn.execute("INSERT INTO notes (id, body) VALUES (1, 'old')")
        conn.commit()
    finally:
        conn.close()
    assert user_version(path) == 1, f"setup version was {user_version(path)}"

    asyncio.run(run_migrations(path, migrations, folder))

    backup = tmp_path / "pepperbot.before-v2.db"
    assert backup.exists(), f"backup missing, files are {list(tmp_path.iterdir())}"
    assert user_version(backup) == 1, f"backup version was {user_version(backup)}"
    backup_rows = rows_by_table(backup, ("notes",))["notes"]
    assert backup_rows == [(1, "old")], f"backup rows were {backup_rows}"
    mode = stat.S_IMODE(backup.stat().st_mode)
    assert mode == 0o600, f"backup mode was {oct(mode)}"
    assert user_version(path) == 2, f"migrated version was {user_version(path)}"
    assert rows_by_table(path, ("notes",))["notes"] == [], "rewrite did not run"


def test_backup_removes_the_leftovers_of_a_died_one(tmp_path: Path) -> None:
    folder = tmp_path / "migrations"
    write_migration(folder, "001_notes.sql", "CREATE TABLE notes (id INTEGER PRIMARY KEY);\n")
    write_migration(folder, "002_rewrite.sql", "DELETE FROM notes;\n")
    migrations = (
        Migration(1, "001_notes.sql"),
        Migration(2, "002_rewrite.sql", rewrites_data=True),
    )
    path = tmp_path / "pepperbot.db"
    asyncio.run(run_migrations(path, migrations[:1], folder))
    leftovers = [
        tmp_path / "pepperbot.before-v2.db.dead.tmp",
        tmp_path / "pepperbot.before-v2.db.dead.tmp-journal",
    ]
    for leftover in leftovers:
        leftover.write_bytes(b"half")

    asyncio.run(run_migrations(path, migrations, folder))

    found = [leftover.name for leftover in leftovers if leftover.exists()]
    assert found == [], f"leftovers {found} are still there"
    assert (tmp_path / "pepperbot.before-v2.db").exists(), "the backup is missing"


def test_new_database_gets_no_backup(tmp_path: Path) -> None:
    folder = tmp_path / "migrations"
    write_migration(folder, "001_notes.sql", "CREATE TABLE notes (id INTEGER PRIMARY KEY);\n")
    write_migration(folder, "002_rewrite.sql", "DELETE FROM notes;\n")
    migrations = (
        Migration(1, "001_notes.sql"),
        Migration(2, "002_rewrite.sql", rewrites_data=True),
    )
    path = tmp_path / "pepperbot.db"
    asyncio.run(run_migrations(path, migrations, folder))
    found = backups(path)
    assert found == [], f"unexpected backups {found}"
    assert user_version(path) == 2, f"user_version was {user_version(path)}"


def test_migration_without_rewrite_flag_gets_no_backup(tmp_path: Path) -> None:
    folder = tmp_path / "migrations"
    write_migration(folder, "001_notes.sql", "CREATE TABLE notes (id INTEGER PRIMARY KEY);\n")
    write_migration(folder, "002_more.sql", "CREATE TABLE more (id INTEGER PRIMARY KEY);\n")
    migrations = (Migration(1, "001_notes.sql"), Migration(2, "002_more.sql"))
    path = tmp_path / "pepperbot.db"
    asyncio.run(run_migrations(path, migrations, folder))
    found = backups(path)
    assert found == [], f"unexpected backups {found}"
    assert user_version(path) == 2, f"user_version was {user_version(path)}"


def test_second_run_with_nothing_pending_writes_no_backup(tmp_path: Path) -> None:
    folder = tmp_path / "migrations"
    write_migration(folder, "001_notes.sql", "CREATE TABLE notes (id INTEGER PRIMARY KEY);\n")
    write_migration(folder, "002_rewrite.sql", "DELETE FROM notes;\n")
    migrations = (
        Migration(1, "001_notes.sql"),
        Migration(2, "002_rewrite.sql", rewrites_data=True),
    )
    path = tmp_path / "pepperbot.db"
    asyncio.run(run_migrations(path, migrations[:1], folder))
    asyncio.run(run_migrations(path, migrations, folder))
    found = backups(path)
    assert len(found) == 1, f"expected one backup, found {found}"
    before = found[0].read_bytes()
    asyncio.run(run_migrations(path, migrations, folder))
    after = backups(path)
    assert after == found, f"backups changed from {found} to {after}"
    assert after[0].read_bytes() == before, "backup contents changed on a second run"


def test_newer_database_is_left_alone(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "pepperbot.db"
    conn = sqlite3.connect(path)
    try:
        conn.execute("PRAGMA user_version = 99")
        conn.commit()
    finally:
        conn.close()

    with caplog.at_level(logging.WARNING, logger="PepperBot.Migrations"):
        asyncio.run(run_migrations(path))

    assert user_version(path) == 99, f"user_version was {user_version(path)}"
    tables = table_names(path)
    assert tables == set(), f"tables were created: {sorted(tables)}"
    warnings = [record for record in caplog.records if record.levelno == logging.WARNING]
    assert len(warnings) == 1, f"warnings were {[w.getMessage() for w in warnings]}"
    assert "newer" in warnings[0].getMessage(), f"warning said {warnings[0].getMessage()}"


def test_migration_with_an_unclosed_comment_is_rejected(tmp_path: Path) -> None:
    folder = tmp_path / "migrations"
    write_migration(folder, "001_kept.sql", "CREATE TABLE kept (id INTEGER PRIMARY KEY);\n")
    write_migration(
        folder,
        "002_open.sql",
        "/* never closed\nCREATE TABLE lost (id INTEGER PRIMARY KEY);\n",
    )
    migrations = (Migration(1, "001_kept.sql"), Migration(2, "002_open.sql"))
    path = tmp_path / "pepperbot.db"

    async def scenario() -> tuple[str, bool]:
        conn = await aiosqlite.connect(str(path))
        try:
            with pytest.raises(RuntimeError) as caught:
                await migrate(conn, str(path), migrations, folder)
            return str(caught.value), conn.in_transaction
        finally:
            await conn.close()

    message, in_transaction = asyncio.run(scenario())
    assert "002_open.sql" in message, f"error message was {message!r}"
    assert not in_transaction, "the connection stayed in a transaction"
    assert user_version(path) == 1, f"user_version was {user_version(path)}"
    tables = table_names(path)
    assert tables == {"kept"}, f"tables were {sorted(tables)}"


def test_migration_that_leaves_the_version_behind_is_rejected(tmp_path: Path) -> None:
    folder = tmp_path / "migrations"
    write_migration(folder, "001_kept.sql", "CREATE TABLE kept (id INTEGER PRIMARY KEY);\n")
    write_migration(
        folder,
        "002_version.sql",
        "CREATE TABLE half (id INTEGER PRIMARY KEY);\nCOMMIT;\n/* never closed\n",
    )
    migrations = (Migration(1, "001_kept.sql"), Migration(2, "002_version.sql"))
    path = tmp_path / "pepperbot.db"

    async def scenario() -> str:
        conn = await aiosqlite.connect(str(path))
        try:
            with pytest.raises(RuntimeError) as caught:
                await migrate(conn, str(path), migrations, folder)
            return str(caught.value)
        finally:
            await conn.close()

    message = asyncio.run(scenario())
    assert "002_version.sql" in message, f"error message was {message!r}"
    assert user_version(path) == 1, f"user_version was {user_version(path)}"


def test_rebuilding_a_parent_table_keeps_child_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "migrations"
    write_migration(
        folder,
        "001_parents.sql",
        "CREATE TABLE parents (id INTEGER PRIMARY KEY, name TEXT NOT NULL);\n"
        "CREATE TABLE children (id INTEGER PRIMARY KEY,"
        " parent_id INTEGER NOT NULL REFERENCES parents(id) ON DELETE CASCADE);\n",
    )
    write_migration(
        folder,
        "002_rebuild.sql",
        "CREATE TABLE parents_new (id INTEGER PRIMARY KEY, name TEXT NOT NULL);\n"
        "INSERT INTO parents_new (id, name) SELECT id, name FROM parents;\n"
        "DROP TABLE parents;\n"
        "ALTER TABLE parents_new RENAME TO parents;\n",
    )
    migrations = (Migration(1, "001_parents.sql"), Migration(2, "002_rebuild.sql"))
    path = tmp_path / "pepperbot.db"
    asyncio.run(run_migrations(path, migrations[:1], folder))
    conn = sqlite3.connect(path)
    try:
        conn.execute("INSERT INTO parents (id, name) VALUES (1, 'a')")
        conn.execute("INSERT INTO children (id, parent_id) VALUES (1, 1)")
        conn.commit()
    finally:
        conn.close()

    async def custom_migrate(conn: aiosqlite.Connection, db_path: str) -> None:
        await migrate(conn, db_path, migrations, folder)

    monkeypatch.setattr(db_module, "migrate", custom_migrate)

    async def scenario() -> tuple[list[tuple[Any, ...]], int]:
        database = Database(str(path))
        await database.init()
        try:
            async with database.conn.execute("SELECT id, parent_id FROM children") as cur:
                children = [tuple(row) for row in await cur.fetchall()]
            async with database.conn.execute("PRAGMA foreign_keys") as cur:
                row = await cur.fetchone()
        finally:
            await database.close()
        return children, int(row[0]) if row else 0

    children, foreign_keys = asyncio.run(scenario())
    assert children == [(1, 1)], f"child rows after rebuilding parents: {children}"
    assert foreign_keys == 1, f"PRAGMA foreign_keys after init was {foreign_keys}"


def link(thread_id: int, slug: str = "some-slug") -> str:
    return f"https://www.pepper.pl/promocje/{slug}-{thread_id}"


def make_production_database(path: Path) -> None:
    conn = sqlite3.connect(path)
    try:
        conn.executescript(OLD_SCHEMA)
        conn.executemany(
            "INSERT INTO alerts (id, user_id, query, max_price) VALUES (?, ?, ?, ?)",
            [(1, 42, "laptop", 999.0), (2, 42, "kubek", None), (3, 43, "mysz", None)],
        )
        conn.executemany(
            "INSERT INTO sent_deals (deal_id, sent_at) VALUES (?, ?)",
            [
                (link(1400001), "2026-11-28 09:00:01"),
                (link(1400002), "2026-11-28 09:00:02"),
                (link(1400002, "other-slug"), "2026-11-28 09:00:03"),
                ("deal-1", "2026-11-28 09:00:04"),
            ],
        )
        conn.executemany(
            "INSERT INTO alert_history (alert_id, deal_id, seen_at) VALUES (?, ?, ?)",
            [
                (1, link(1400001), "2026-11-28 09:00:05"),
                (1, link(1400002), "2026-11-28 09:00:06"),
                (2, link(1400001), "2026-11-28 09:00:07"),
                (3, link(1400002), "2026-11-28 09:00:08"),
                (2, "deal-1", "2026-11-28 09:00:09"),
                (99, link(1400003), "2026-11-28 09:00:10"),
                (99, link(1400004), "2026-11-28 09:00:11"),
                (99, link(1400005), "2026-11-28 09:00:12"),
            ],
        )
        conn.execute(
            "INSERT INTO category_configs"
            " (id, guild_id, slug, channel_id, schedule_type, schedule_time)"
            " VALUES (1, 7, 'gry', 1001, 'daily', '09:00')"
        )
        conn.executemany(
            "INSERT INTO category_sent_deals (category_id, deal_id, sent_at) VALUES (?, ?, ?)",
            [
                (1, link(1400001), "2026-11-28 09:01:01"),
                (1, link(1400002), "2026-11-28 09:01:02"),
                (1, link(1400003), "2026-11-28 09:01:03"),
                (1, "deal-2", "2026-11-28 09:01:04"),
                (77, link(1400004), "2026-11-28 09:01:05"),
            ],
        )
        conn.commit()
    finally:
        conn.close()


def delivery_rows(path: Path) -> list[tuple[Any, ...]]:
    conn = sqlite3.connect(path)
    try:
        return conn.execute(
            "SELECT recipient, thread_id, state, deal, message_id, offered_at, finished_at"
            " FROM deliveries ORDER BY recipient, thread_id"
        ).fetchall()
    finally:
        conn.close()


def report_lines(caplog: pytest.LogCaptureFixture, version: int = 3) -> list[str]:
    prefix = f"migration {version}: "
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == "PepperBot.Migrations"
        and record.levelno == logging.INFO
        and record.getMessage().startswith(prefix)
    ]


def test_production_shape_carries_the_histories_over(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "pepperbot.db"
    make_production_database(path)
    old_rows = rows_by_table(path, OLD_TABLES)
    assert user_version(path) == 0, f"old database had version {user_version(path)}"

    with caplog.at_level(logging.INFO, logger="PepperBot.Migrations"):
        boot_database(path)

    assert user_version(path) == 7, f"user_version was {user_version(path)}"
    rows = delivery_rows(path)
    carried = [(row[0], row[1]) for row in rows]
    expected_carried = sorted(
        [
            ("flights", 1400001),
            ("flights", 1400002),
            ("user:42", 1400001),
            ("user:42", 1400002),
            ("user:43", 1400002),
            ("category:1", 1400001),
            ("category:1", 1400002),
            ("category:1", 1400003),
        ]
    )
    assert carried == expected_carried, f"deliveries held {carried}"
    for recipient, thread_id, state, deal, message_id, offered_at, finished_at in rows:
        seen = (state, deal, message_id)
        assert seen == ("sent", None, None), f"{recipient} {thread_id} had {seen}"
        assert offered_at is not None, f"{recipient} {thread_id} had no offered_at"
        assert offered_at == finished_at, (
            f"{recipient} {thread_id} had offered_at {offered_at} and finished_at {finished_at}"
        )
    first = [row for row in rows if row[:2] == ("flights", 1400001)]
    assert len(first) == 1, f"flights 1400001 rows: {first}"
    assert first[0][5] == 1795856401.0, f"2026-11-28 09:00:01 became {first[0][5]}"

    migrated = dict(old_rows)
    migrated["category_configs"] = [(*row, None) for row in old_rows["category_configs"]]
    assert rows_by_table(path, OLD_TABLES) == migrated, "the old tables changed"
    backup = tmp_path / "pepperbot.before-v3.db"
    assert backup.exists(), (
        f"backup missing, files are {sorted(p.name for p in tmp_path.iterdir())}"
    )
    mode = stat.S_IMODE(backup.stat().st_mode)
    assert mode == 0o600, f"backup mode was {oct(mode)}"
    assert user_version(backup) == 0, f"backup version was {user_version(backup)}"
    assert rows_by_table(backup, OLD_TABLES) == old_rows, "the backup lacks the old rows"
    assert report_lines(caplog) == [
        "migration 3: sent_deals: 4 rows, 2 carried over, 1 merged, 1 unreadable",
        "migration 3: alert_history: 8 rows, 3 carried over, 1 merged,"
        " 3 of deleted alerts left behind, 1 unreadable",
        "migration 3: category_sent_deals: 5 rows, 3 carried over, 0 merged,"
        " 1 of deleted digests left behind, 1 unreadable",
    ], f"report lines were {report_lines(caplog)}"


def test_second_boot_changes_nothing(tmp_path: Path) -> None:
    path = tmp_path / "pepperbot.db"
    make_production_database(path)
    boot_database(path)
    tables = sorted(ALL_TABLES)
    before_rows = rows_by_table(path, tables)
    before_schema = schema_rows(path)
    before_backups = backups(path)
    assert len(before_backups) == 1, f"expected one backup, found {before_backups}"

    boot_database(path)

    after_rows = rows_by_table(path, tables)
    assert after_rows == before_rows, f"rows changed from {before_rows} to {after_rows}"
    assert schema_rows(path) == before_schema, "schema changed on the second boot"
    assert backups(path) == before_backups, (
        f"backups changed from {before_backups} to {backups(path)}"
    )


def test_fresh_database_logs_a_zero_report_and_gets_no_backup(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "pepperbot.db"

    with caplog.at_level(logging.INFO, logger="PepperBot.Migrations"):
        boot_database(path)

    assert user_version(path) == 7, f"user_version was {user_version(path)}"
    assert rows_by_table(path, ("deliveries",))["deliveries"] == [], "deliveries was not empty"
    assert backups(path) == [], f"unexpected backups {backups(path)}"
    assert report_lines(caplog) == [
        "migration 3: sent_deals: 0 rows, 0 carried over, 0 merged, 0 unreadable",
        "migration 3: alert_history: 0 rows, 0 carried over, 0 merged,"
        " 0 of deleted alerts left behind, 0 unreadable",
        "migration 3: category_sent_deals: 0 rows, 0 carried over, 0 merged,"
        " 0 of deleted digests left behind, 0 unreadable",
    ], f"report lines were {report_lines(caplog)}"


@pytest.mark.parametrize(
    ("values", "what"),
    [
        pytest.param(
            ("flights", 1400001, "sent", "deal-1", None),
            "a sent row with a deal but without a message id",
            id="sent-deal-without-message",
        ),
        pytest.param(
            ("flights", 1400001, "waiting", None, None),
            "a waiting row without a deal",
            id="waiting-without-deal",
        ),
        pytest.param(
            ("flights", 1400001, "sending", "deal-1", None),
            "a sending row without a nonce",
            id="sending-without-nonce",
        ),
    ],
)
def test_deliveries_check_constraints(
    tmp_path: Path, values: tuple[Any, ...], what: str
) -> None:
    path = tmp_path / "pepperbot.db"
    boot_database(path)
    conn = sqlite3.connect(path)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO deliveries (recipient, thread_id, state, deal, message_id)"
                " VALUES (?, ?, ?, ?, ?)",
                values,
            )
    finally:
        conn.close()


def test_thread_id_of_survives_odd_input(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "pepperbot.db"
    conn = sqlite3.connect(path)
    try:
        conn.executescript(OLD_SCHEMA)
        conn.execute("INSERT INTO sent_deals (deal_id) VALUES (NULL)")
        conn.execute("INSERT INTO sent_deals (deal_id) VALUES ('')")
        conn.execute("INSERT INTO sent_deals (deal_id) VALUES (?)", ("1" * 30,))
        conn.execute("INSERT INTO sent_deals (deal_id) VALUES (?)", (b"\x00\x01",))
        conn.commit()
    finally:
        conn.close()

    with caplog.at_level(logging.INFO, logger="PepperBot.Migrations"):
        boot_database(path)

    assert user_version(path) == 7, f"user_version was {user_version(path)}"
    lines = report_lines(caplog)
    expected = "migration 3: sent_deals: 4 rows, 0 carried over, 0 merged, 4 unreadable"
    assert lines[0] == expected, f"first report line was {lines[0]!r}"

    folder = tmp_path / "migrations"
    write_migration(
        folder,
        "001_odd.sql",
        "CREATE TABLE odd (value);\n"
        f"INSERT INTO odd (value) VALUES (NULL), (''), (42), ('{'1' * 30}'), (x'00');\n",
    )
    other = tmp_path / "other.db"
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="PepperBot.Migrations"):
        asyncio.run(
            run_migrations(
                other,
                (Migration(1, "001_odd.sql", report="SELECT thread_id_of(value) FROM odd"),),
                folder,
            )
        )
    assert user_version(other) == 1, f"user_version was {user_version(other)}"
    odd_lines = report_lines(caplog, version=1)
    assert odd_lines == ["migration 1: None"] * 5, f"report lines were {odd_lines}"


def test_a_broken_report_still_applies_and_warns(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    folder = tmp_path / "migrations"
    write_migration(folder, "001_notes.sql", "CREATE TABLE notes (id INTEGER PRIMARY KEY);\n")
    migrations = (Migration(1, "001_notes.sql", report="SELECT id FROM no_such_table"),)
    path = tmp_path / "pepperbot.db"

    with caplog.at_level(logging.WARNING, logger="PepperBot.Migrations"):
        asyncio.run(run_migrations(path, migrations, folder))

    assert user_version(path) == 1, f"user_version was {user_version(path)}"
    tables = table_names(path)
    assert tables == {"notes"}, f"tables were {sorted(tables)}"
    warnings = [
        record
        for record in caplog.records
        if record.name == "PepperBot.Migrations" and record.levelno == logging.WARNING
    ]
    assert len(warnings) == 1, f"warnings were {[w.getMessage() for w in warnings]}"
    assert "report" in warnings[0].getMessage(), f"warning said {warnings[0].getMessage()}"
