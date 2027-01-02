from __future__ import annotations

import calendar
import datetime
import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import Any, Literal, cast, get_args

from .config import Config
from .db import Database

logger = logging.getLogger("PepperBot.Timetable")

Kind = Literal["daily", "weekly", "biweekly", "monthly"]

PERIODS: dict[Kind, datetime.timedelta] = {
    "daily": datetime.timedelta(days=1),
    "weekly": datetime.timedelta(days=7),
    "biweekly": datetime.timedelta(days=14),
    "monthly": datetime.timedelta(days=31),
}
WEEKDAYS = (
    "monday", "tuesday", "wednesday", "thursday",
    "friday", "saturday", "sunday",
)
_TIME = re.compile(r"([01]?\d|2[0-3]):([0-5]\d)")
_DAY_LIMIT = 100
MISSED_LIMIT = 1000
# the old bot sent up to 2 minutes early
_EARLY = datetime.timedelta(minutes=3)
# on top of two periods, the longest gap when the clock change removes a run
_SLACK = datetime.timedelta(days=3)
_UTC = datetime.timezone.utc


@dataclass(frozen=True)
class Schedule:
    kind: Kind
    hour: int
    minute: int
    weekday: int | None = None  # Monday is 0
    day: int | None = None  # day of month
    anchor: datetime.date | None = None  # a day on which a biweekly digest runs

    @classmethod
    def parse(cls, kind: str, time: str, weekday: str | None, day: int | None) -> Schedule:
        if kind not in get_args(Kind):
            raise ValueError(f"unknown schedule kind {kind!r}")
        match = _TIME.fullmatch(time)
        if match is None:
            raise ValueError(f"time {time!r} is not HH:MM")
        hour, minute = int(match[1]), int(match[2])
        if kind in ("weekly", "biweekly"):
            name = (weekday or "").lower()
            if name not in WEEKDAYS:
                raise ValueError(f"{kind} needs a weekday, not {weekday!r}")
            return cls(cast(Kind, kind), hour, minute, weekday=WEEKDAYS.index(name))
        if kind == "monthly":
            if not isinstance(day, int) or not 1 <= day <= 31:
                raise ValueError(f"monthly needs a day from 1 to 31, not {day!r}")
            return cls("monthly", hour, minute, day=day)
        return cls("daily", hour, minute)

    @property
    def text(self) -> str:
        text = f"{self.kind} {self.hour:02d}:{self.minute:02d}"
        if self.weekday is not None:
            return f"{text} {WEEKDAYS[self.weekday]}"
        if self.day is not None:
            return f"{text} {self.day}"
        return text


def _local_day(moment: datetime.datetime) -> datetime.date:
    return moment.astimezone(Config.TIMEZONE).date()


def _local(moment: datetime.datetime) -> str:
    return moment.astimezone(Config.TIMEZONE).strftime("%Y-%m-%d %H:%M")


def _runs_on(schedule: Schedule, day: datetime.date) -> bool:
    if schedule.kind == "daily":
        return True
    if schedule.kind == "monthly":
        assert schedule.day is not None
        return day.day == min(schedule.day, calendar.monthrange(day.year, day.month)[1])
    if day.weekday() != schedule.weekday:
        return False
    if schedule.kind == "biweekly" and schedule.anchor is not None:
        return (day - schedule.anchor).days % 14 == 0
    return True


def _run_on(schedule: Schedule, day: datetime.date) -> datetime.datetime | None:
    """The run of that local day in UTC, if it has one."""
    if not _runs_on(schedule, day):
        return None
    wall = datetime.datetime.combine(day, datetime.time(schedule.hour, schedule.minute))
    moment = wall.replace(tzinfo=Config.TIMEZONE).astimezone(_UTC)
    # skipped by the clock change
    if moment.astimezone(Config.TIMEZONE).replace(tzinfo=None) != wall:
        return None
    return moment


def next_run(schedule: Schedule, after: datetime.datetime) -> datetime.datetime:
    after = after.astimezone(_UTC)
    start = _local_day(after)
    for offset in range(_DAY_LIMIT):
        moment = _run_on(schedule, start + datetime.timedelta(days=offset))
        if moment is not None and moment > after:
            return moment
    raise RuntimeError(f"no run of {schedule.text!r} within {_DAY_LIMIT} days")


def runs_between(
    schedule: Schedule, first: datetime.datetime, end: datetime.datetime
) -> list[datetime.datetime]:
    """The run at `first` and those after it, before `end`; stops above MISSED_LIMIT."""
    runs: list[datetime.datetime] = []
    moment = first
    while moment < end and len(runs) <= MISSED_LIMIT:
        runs.append(moment)
        moment = next_run(schedule, moment)
    return runs


def _latest_run(schedule: Schedule, until: datetime.datetime) -> datetime.datetime:
    until = until.astimezone(_UTC)
    start = _local_day(until)
    for offset in range(_DAY_LIMIT):
        moment = _run_on(schedule, start - datetime.timedelta(days=offset))
        if moment is not None and moment <= until:
            return moment
    raise RuntimeError(f"no run of {schedule.text!r} in the last {_DAY_LIMIT} days")


def _anchored(schedule: Schedule, moment: datetime.datetime) -> Schedule:
    if schedule.kind != "biweekly":
        return schedule
    return replace(schedule, anchor=_local_day(moment))


@dataclass(frozen=True)
class Entry:
    name: str
    schedule: Schedule
    last_run: datetime.datetime | None = None


@dataclass(frozen=True)
class Run:
    name: str
    schedule: Schedule  # biweekly: anchor is the local day of `planned`
    planned: datetime.datetime
    first: datetime.datetime  # the oldest run that is not done
    progress: str | None = None
    covered: datetime.datetime | None = None


@dataclass(frozen=True)
class _Row:
    schedule: str
    next_run: datetime.datetime
    progress: str | None
    # planned time of the last run that was offered everything the feed had
    covered: datetime.datetime | None


def _moment(value: Any) -> datetime.datetime:
    stamp = float(value)
    if not stamp >= 0:
        raise ValueError(f"{value!r} is out of range")
    return datetime.datetime.fromtimestamp(stamp, tz=_UTC)


class Timetable:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def plan(
        self, entry: Entry, now: datetime.datetime, *, covered: datetime.datetime | None = None
    ) -> None:
        now = now.astimezone(_UTC)
        schedule = entry.schedule
        last = None if entry.last_run is None else entry.last_run.astimezone(_UTC)
        if last is not None and last > now:
            # the server clock was ahead for a while
            last = None
        if last is not None and schedule.kind == "biweekly" and schedule.anchor is None:
            day = _local_day(last + _EARLY)
            if day.weekday() == schedule.weekday:
                schedule = replace(schedule, anchor=day)
        planned = next_run(schedule, now)
        if last is not None and last >= planned - _EARLY:
            planned = next_run(schedule, planned)
        await self._store(entry.name, schedule.text, planned, covered)

    async def due(self, entries: Iterable[Entry], now: datetime.datetime) -> list[Run]:
        now = now.astimezone(_UTC)
        stored = await self._rows()
        runs: list[Run] = []
        for entry in entries:
            row = stored.get(entry.name)
            if row is None or row.schedule != entry.schedule.text:
                if row is not None and row.next_run <= now:
                    logger.warning(
                        "%s: the schedule changed, the open run of %s is dropped and its "
                        "deals wait for the next one",
                        entry.name, _local(row.next_run),
                    )
                await self.plan(entry, now)
                continue
            first = row.next_run
            if first > now + 2 * PERIODS[entry.schedule.kind] + _SLACK:
                logger.error(
                    "%s: unusable planned run, planned again: %s",
                    entry.name, f"{first:%Y-%m-%d %H:%M} UTC is too far ahead",
                )
                await self.plan(entry, now)
                continue
            if first > now:
                continue
            try:
                planned = _latest_run(_anchored(entry.schedule, first), now)
            except RuntimeError as exc:
                logger.error("%s: unusable planned run, planned again: %s", entry.name, exc)
                await self.plan(entry, now)
                continue
            schedule = _anchored(entry.schedule, planned)
            covered = None if row.covered is not None and row.covered > now else row.covered
            runs.append(Run(entry.name, schedule, planned, first, row.progress, covered))
        return runs

    async def done(self, run: Run) -> None:
        planned = next_run(run.schedule, run.planned)
        async with self.db.transaction() as conn:
            await conn.execute(
                "UPDATE digest_runs SET next_run = ?, progress = NULL "
                "WHERE digest = ? AND schedule = ?",
                (planned.timestamp(), run.name, run.schedule.text),
            )

    async def save_progress(self, run: Run, text: str, *, covered: bool = False) -> None:
        async with self.db.transaction() as conn:
            await conn.execute(
                "UPDATE digest_runs SET progress = ?, covered = COALESCE(?, covered) "
                "WHERE digest = ? AND schedule = ?",
                (
                    text,
                    run.planned.timestamp() if covered else None,
                    run.name,
                    run.schedule.text,
                ),
            )

    async def resume(self, entry: Entry, now: datetime.datetime) -> None:
        now = now.astimezone(_UTC)
        row = (await self._rows()).get(entry.name)
        if row is None or row.schedule != entry.schedule.text:
            await self.plan(entry, now)
            return
        if row.next_run > now:
            return
        try:
            planned = next_run(_anchored(entry.schedule, row.next_run), now)
        except RuntimeError as exc:
            logger.error("%s: unusable planned run, planned again: %s", entry.name, exc)
            await self.plan(entry, now)
            return
        await self._store(entry.name, entry.schedule.text, planned)

    async def raise_covered(
        self, name: str, least: datetime.datetime, *, planned_before: datetime.datetime
    ) -> bool:
        """Whether a known value was moved forward; only when the last planned run is that old."""
        async with self.db.transaction() as conn:
            # next_run stays at the first undone run, its progress knows the latest
            cur = await conn.execute(
                "UPDATE digest_runs SET covered = ? WHERE digest = ? AND covered < ? "
                "AND COALESCE("
                "CASE WHEN json_valid(progress) THEN json_extract(progress, '$.planned') END, "
                "next_run) < ?",
                (least.timestamp(), name, least.timestamp(), planned_before.timestamp()),
            )
        return cur.rowcount > 0

    async def forget(self, name: str) -> None:
        async with self.db.transaction() as conn:
            await conn.execute("DELETE FROM digest_runs WHERE digest = ?", (name,))

    async def _rows(self) -> dict[str, _Row]:
        async with self.db.conn.execute(
            "SELECT digest, schedule, next_run, progress, covered FROM digest_runs"
        ) as cur:
            rows = await cur.fetchall()
        found: dict[str, _Row] = {}
        for row in rows:
            name, covered = str(row["digest"]), row["covered"]
            try:
                found[name] = _Row(
                    str(row["schedule"]),
                    _moment(row["next_run"]),
                    row["progress"],
                    None if covered is None else _moment(covered),
                )
            except (TypeError, ValueError, OverflowError, OSError) as exc:
                logger.error("%s: unreadable planned run dropped: %s", name, exc)
                await self._drop(name, row["next_run"], covered)
        return found

    async def _drop(self, name: str, planned: Any, covered: Any) -> None:
        # only the row that was read: it may have been planned again since
        async with self.db.transaction() as conn:
            await conn.execute(
                "DELETE FROM digest_runs WHERE digest = ? AND next_run IS ? AND covered IS ?",
                (name, planned, covered),
            )

    async def _store(
        self,
        name: str,
        schedule: str,
        planned: datetime.datetime,
        covered: datetime.datetime | None = None,
    ) -> None:
        async with self.db.transaction() as conn:
            await conn.execute(
                "INSERT INTO digest_runs (digest, schedule, next_run, covered) "
                "VALUES (?, ?, ?, ?) ON CONFLICT(digest) DO UPDATE SET "
                "schedule = excluded.schedule, next_run = excluded.next_run, progress = NULL, "
                "covered = COALESCE(excluded.covered, covered)",
                (name, schedule, planned.timestamp(), covered and covered.timestamp()),
            )
