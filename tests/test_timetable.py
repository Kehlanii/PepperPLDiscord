from __future__ import annotations

import asyncio
import datetime
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from utils.db import Database
from utils.timetable import (
    MISSED_LIMIT,
    Entry,
    Run,
    Schedule,
    Timetable,
    next_run,
    runs_between,
)

WARSAW = ZoneInfo("Europe/Warsaw")
NAME = "category:1"


def at(text: str, fold: int = 0) -> datetime.datetime:
    parsed = datetime.datetime.fromisoformat(text)
    return parsed.replace(tzinfo=WARSAW, fold=fold).astimezone(datetime.timezone.utc)


def schedule(text: str, anchor: str | None = None) -> Schedule:
    kind, time, *rest = text.split()
    weekday = rest[0] if rest and kind != "monthly" else None
    day = int(rest[0]) if rest and kind == "monthly" else None
    parsed = Schedule.parse(kind, time, weekday, day)
    if anchor is None:
        return parsed
    return Schedule(
        parsed.kind,
        parsed.hour,
        parsed.minute,
        parsed.weekday,
        anchor=datetime.date.fromisoformat(anchor),
    )


def chain(planned: Schedule, after: str, count: int) -> list[str]:
    moment = at(after)
    found: list[str] = []
    for _ in range(count):
        moment = next_run(planned, moment)
        found.append(moment.astimezone(WARSAW).strftime("%Y-%m-%d %H:%M"))
    return found


@pytest.mark.parametrize(
    ("text", "anchor", "after", "expected"),
    [
        pytest.param(
            "daily 09:00",
            None,
            "2027-01-12 08:00",
            ["2027-01-12 09:00", "2027-01-13 09:00"],
            id="daily",
        ),
        pytest.param(
            "weekly 09:00 monday",
            None,
            "2027-01-12 08:00",
            ["2027-01-18 09:00", "2027-01-25 09:00"],
            id="weekly",
        ),
        pytest.param(
            "biweekly 09:00 monday",
            None,
            "2027-01-12 08:00",
            ["2027-01-18 09:00", "2027-01-25 09:00"],
            id="biweekly_without_anchor",
        ),
        pytest.param(
            "biweekly 09:00 monday",
            "2027-01-11",
            "2027-01-12 08:00",
            ["2027-01-25 09:00", "2027-02-08 09:00"],
            id="biweekly",
        ),
        pytest.param(
            "biweekly 09:00 monday",
            "2027-03-01",
            "2027-01-12 08:00",
            ["2027-01-18 09:00", "2027-02-01 09:00"],
            id="biweekly_later_anchor",
        ),
        pytest.param(
            "monthly 09:00 28",
            None,
            "2027-01-28 09:00",
            ["2027-02-28 09:00", "2027-03-28 09:00"],
            id="day_28",
        ),
        pytest.param(
            "monthly 09:00 29",
            None,
            "2027-01-29 09:00",
            ["2027-02-28 09:00", "2027-03-29 09:00"],
            id="day_29",
        ),
        pytest.param(
            "monthly 09:00 30",
            None,
            "2027-01-30 09:00",
            ["2027-02-28 09:00", "2027-03-30 09:00"],
            id="day_30",
        ),
        pytest.param(
            "monthly 09:00 31",
            None,
            "2027-01-31 09:00",
            ["2027-02-28 09:00", "2027-03-31 09:00", "2027-04-30 09:00"],
            id="day_31",
        ),
        pytest.param(
            "monthly 09:00 30",
            None,
            "2028-02-01 00:00",
            ["2028-02-29 09:00"],
            id="leap_year",
        ),
        pytest.param(
            "daily 02:30",
            None,
            "2027-03-27 01:00",
            ["2027-03-27 02:30", "2027-03-29 02:30"],
            id="no_0230",
        ),
        pytest.param(
            "daily 09:00",
            None,
            "2027-03-27 09:00",
            ["2027-03-28 09:00", "2027-03-29 09:00"],
            id="spring_0900",
        ),
        pytest.param(
            "daily 02:30",
            None,
            "2027-10-30 03:00",
            ["2027-10-31 02:30", "2027-11-01 02:30"],
            id="two_0230",
        ),
        pytest.param(
            "daily 09:00",
            None,
            "2027-10-30 09:00",
            ["2027-10-31 09:00", "2027-11-01 09:00"],
            id="autumn_0900",
        ),
    ],
)
def test_next_runs(text: str, anchor: str | None, after: str, expected: list[str]) -> None:
    assert chain(schedule(text, anchor), after, len(expected)) == expected


def test_next_run_is_utc_and_strictly_later() -> None:
    daily = schedule("daily 09:00")
    run = next_run(daily, at("2027-01-12 09:00"))
    assert run == at("2027-01-13 09:00")
    assert run.tzinfo == datetime.timezone.utc


def test_first_0230_is_the_run() -> None:
    run = next_run(schedule("daily 02:30"), at("2027-10-31 00:00"))
    assert run == at("2027-10-31 02:30", fold=0)


def test_after_in_the_second_0230() -> None:
    second = datetime.datetime(2027, 10, 31, 2, 30, tzinfo=WARSAW, fold=1)
    assert next_run(schedule("daily 02:30"), second) == at("2027-11-01 02:30")
    assert next_run(schedule("daily 02:45"), second) == at("2027-11-01 02:45")


def test_after_in_any_zone() -> None:
    daily = schedule("daily 09:00")
    utc = datetime.datetime(2027, 1, 12, 7, 59, tzinfo=datetime.timezone.utc)
    warsaw = datetime.datetime(2027, 1, 12, 8, 59, tzinfo=WARSAW)
    assert next_run(daily, utc) == next_run(daily, warsaw) == at("2027-01-12 09:00")


@pytest.mark.parametrize(
    ("kind", "time", "weekday", "day", "text"),
    [
        ("daily", "9:00", None, None, "daily 09:00"),
        ("daily", "09:00", "monday", 3, "daily 09:00"),
        ("weekly", "23:59", "Monday", None, "weekly 23:59 monday"),
        ("biweekly", "0:05", "SUNDAY", None, "biweekly 00:05 sunday"),
        ("monthly", "09:00", None, 31, "monthly 09:00 31"),
    ],
)
def test_parse(kind: str, time: str, weekday: str | None, day: int | None, text: str) -> None:
    assert Schedule.parse(kind, time, weekday, day).text == text


@pytest.mark.parametrize(
    ("kind", "time", "weekday", "day"),
    [
        ("hourly", "09:00", None, None),
        ("daily", "25:00", None, None),
        ("daily", "09:60", None, None),
        ("daily", "09:00\n", None, None),
        ("daily", "nine", None, None),
        ("weekly", "09:00", None, None),
        ("biweekly", "09:00", "poniedzialek", None),
        ("monthly", "09:00", None, None),
        ("monthly", "09:00", None, 0),
        ("monthly", "09:00", None, 32),
    ],
)
def test_parse_refuses(kind: str, time: str, weekday: str | None, day: int | None) -> None:
    with pytest.raises(ValueError, match=r"\w"):
        Schedule.parse(kind, time, weekday, day)


Scenario = Callable[[Timetable], Awaitable[None]]


def with_timetable(tmp_path: Path, scenario: Scenario) -> None:
    async def run() -> None:
        database = Database(str(tmp_path / "pepperbot.db"))
        await database.init()
        try:
            await scenario(Timetable(database))
        finally:
            await database.close()

    asyncio.run(run())


async def stored(timetable: Timetable) -> str | None:
    async with timetable.db.conn.execute(
        "SELECT next_run FROM digest_runs WHERE digest = ?", (NAME,)
    ) as cur:
        row = await cur.fetchone()
    if row is None:
        return None
    moment = datetime.datetime.fromtimestamp(row[0], tz=WARSAW)
    return moment.strftime("%Y-%m-%d %H:%M")


async def rewrite_next_run(timetable: Timetable, stamp: float) -> None:
    async with timetable.db.transaction() as conn:
        await conn.execute(
            "UPDATE digest_runs SET next_run = ? WHERE digest = ?", (stamp, NAME)
        )


async def one_due(timetable: Timetable, entry: Entry, now: str) -> Run:
    runs = await timetable.due([entry], at(now))
    assert len(runs) == 1, f"due runs at {now} were {runs}"
    return runs[0]


def test_a_new_entry_is_planned_and_not_due(tmp_path: Path) -> None:
    entry = Entry(NAME, schedule("daily 09:00"))

    async def scenario(timetable: Timetable) -> None:
        assert await timetable.due([entry], at("2027-01-12 08:00")) == []
        assert await stored(timetable) == "2027-01-12 09:00"

    with_timetable(tmp_path, scenario)


def test_missed_runs_collapse_into_one(tmp_path: Path) -> None:
    entry = Entry(NAME, schedule("daily 09:00"))

    async def scenario(timetable: Timetable) -> None:
        await timetable.plan(entry, at("2027-01-12 08:00"))
        run = await one_due(timetable, entry, "2027-01-15 12:00")
        assert run.planned == at("2027-01-15 09:00")
        assert await stored(timetable) == "2027-01-12 09:00"
        await timetable.done(run)
        assert await stored(timetable) == "2027-01-16 09:00"
        assert await timetable.due([entry], at("2027-01-15 12:00")) == []

    with_timetable(tmp_path, scenario)


def test_late_biweekly_run_keeps_the_rhythm(tmp_path: Path) -> None:
    entry = Entry(NAME, schedule("biweekly 09:00 monday"))

    async def scenario(timetable: Timetable) -> None:
        await timetable.plan(entry, at("2027-01-12 08:00"))
        run = await one_due(timetable, entry, "2027-01-28 12:00")
        assert run.planned == at("2027-01-18 09:00")
        assert run.schedule.anchor == datetime.date(2027, 1, 18)
        await timetable.done(run)
        assert await stored(timetable) == "2027-02-01 09:00"
        run = await one_due(timetable, entry, "2027-03-03 12:00")
        assert run.planned == at("2027-03-01 09:00")

    with_timetable(tmp_path, scenario)


def test_a_run_that_came_during_the_work_is_due_at_once(tmp_path: Path) -> None:
    entry = Entry(NAME, schedule("daily 09:00"))

    async def scenario(timetable: Timetable) -> None:
        await timetable.plan(entry, at("2027-01-12 08:00"))
        run = await one_due(timetable, entry, "2027-01-13 08:59")
        assert run.planned == at("2027-01-12 09:00")
        await timetable.done(run)
        run = await one_due(timetable, entry, "2027-01-13 09:01")
        assert run.planned == at("2027-01-13 09:00")

    with_timetable(tmp_path, scenario)


@pytest.mark.parametrize(
    ("text", "last_run", "now", "expected"),
    [
        pytest.param(
            "daily 09:00",
            "2027-01-12 08:58",
            "2027-01-12 08:59",
            "2027-01-13 09:00",
            id="just_sent_early",
        ),
        pytest.param(
            "daily 09:00",
            "2027-01-11 09:00",
            "2027-01-12 08:30",
            "2027-01-12 09:00",
            id="sent_yesterday",
        ),
        pytest.param(
            "daily 09:00",
            None,
            "2027-01-12 08:30",
            "2027-01-12 09:00",
            id="never_sent",
        ),
        pytest.param(
            "daily 00:00",
            "2027-01-11 23:58",
            "2027-01-11 23:59",
            "2027-01-13 00:00",
            id="midnight",
        ),
        pytest.param(
            "biweekly 09:00 monday",
            "2027-01-11 08:58",
            "2027-01-12 10:00",
            "2027-01-25 09:00",
            id="biweekly_anchor",
        ),
        pytest.param(
            "biweekly 09:00 monday",
            "2027-01-10 23:58",
            "2027-01-12 10:00",
            "2027-01-25 09:00",
            id="biweekly_anchor_early",
        ),
        pytest.param(
            "biweekly 09:00 monday",
            "2027-01-13 12:00",
            "2027-01-14 10:00",
            "2027-01-18 09:00",
            id="manual_run_is_no_anchor",
        ),
    ],
)
def test_plan_after_the_upgrade(
    tmp_path: Path, text: str, last_run: str | None, now: str, expected: str
) -> None:
    entry = Entry(NAME, schedule(text), None if last_run is None else at(last_run))

    async def scenario(timetable: Timetable) -> None:
        assert await timetable.due([entry], at(now)) == []
        assert await stored(timetable) == expected

    with_timetable(tmp_path, scenario)


def test_changed_schedule_is_planned_again(tmp_path: Path) -> None:
    old = Entry(NAME, schedule("daily 09:00"))
    new = Entry(NAME, schedule("daily 10:00"))

    async def scenario(timetable: Timetable) -> None:
        await timetable.plan(old, at("2027-01-12 08:00"))
        run = await one_due(timetable, old, "2027-01-13 09:30")
        assert await timetable.due([new], at("2027-01-13 09:30")) == []
        assert await stored(timetable) == "2027-01-13 10:00"
        await timetable.done(run)
        assert await stored(timetable) == "2027-01-13 10:00"

    with_timetable(tmp_path, scenario)


@pytest.mark.parametrize(
    ("text", "kept"),
    [
        pytest.param("daily 09:00", False, id="daily"),
        pytest.param("weekly 09:00 tuesday", False, id="weekly"),
        pytest.param("biweekly 09:00 monday", True, id="biweekly"),
        pytest.param("monthly 09:00 28", True, id="monthly"),
    ],
)
def test_next_run_twenty_days_ahead(tmp_path: Path, text: str, kept: bool) -> None:
    entry = Entry(NAME, schedule(text))

    async def scenario(timetable: Timetable) -> None:
        await timetable.plan(entry, at("2027-01-12 08:50"))
        await rewrite_next_run(timetable, at("2027-02-01 08:50").timestamp())
        assert await timetable.due([entry], at("2027-01-12 08:50")) == []
        expected = "2027-02-01 08:50" if kept else "2027-01-12 09:00"
        assert await stored(timetable) == expected

    with_timetable(tmp_path, scenario)


def test_monthly_run_skipped_by_the_clock_change_is_planned_past_it(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    entry = Entry(NAME, schedule("monthly 02:30 28"))

    async def scenario(timetable: Timetable) -> None:
        await timetable.plan(entry, at("2027-02-28 03:00"))
        assert await stored(timetable) == "2027-04-28 02:30"
        with caplog.at_level(logging.WARNING, logger="PepperBot.Timetable"):
            assert await timetable.due([entry], at("2027-02-28 03:01")) == []
        assert not caplog.records, f"logs were {[r.getMessage() for r in caplog.records]}"
        assert await stored(timetable) == "2027-04-28 02:30"

    with_timetable(tmp_path, scenario)


def test_changed_schedule_with_no_due_run_logs_no_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    old = Entry(NAME, schedule("daily 09:00"))
    new = Entry(NAME, schedule("daily 10:00"))

    async def scenario(timetable: Timetable) -> None:
        await timetable.plan(old, at("2027-01-12 10:00"))
        with caplog.at_level(logging.WARNING, logger="PepperBot.Timetable"):
            assert await timetable.due([new], at("2027-01-13 08:00")) == []
        assert not caplog.records, f"logs were {[r.getMessage() for r in caplog.records]}"
        assert await stored(timetable) == "2027-01-13 10:00"

    with_timetable(tmp_path, scenario)


def test_resume_of_a_biweekly_run_at_the_epoch_plans_it_again(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    entry = Entry(NAME, schedule("biweekly 09:00 monday"))

    async def scenario(timetable: Timetable) -> None:
        await timetable.plan(entry, at("2027-01-12 08:00"))
        await rewrite_next_run(timetable, 0.0)
        with caplog.at_level(logging.ERROR, logger="PepperBot.Timetable"):
            await timetable.resume(entry, at("2027-01-12 10:00"))
        assert await stored(timetable) == "2027-01-18 09:00"
        errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
        assert len(errors) == 1, f"errors were {errors}"

    with_timetable(tmp_path, scenario)


def test_resume_does_not_make_up_and_keeps_the_rhythm(tmp_path: Path) -> None:
    entry = Entry(NAME, schedule("biweekly 09:00 monday"))

    async def scenario(timetable: Timetable) -> None:
        await timetable.plan(entry, at("2027-01-12 08:00"))
        await timetable.resume(entry, at("2027-01-13 08:00"))
        assert await stored(timetable) == "2027-01-18 09:00"
        await timetable.resume(entry, at("2027-01-20 08:00"))
        assert await stored(timetable) == "2027-02-01 09:00"
        assert await timetable.due([entry], at("2027-01-20 08:00")) == []

    with_timetable(tmp_path, scenario)


def test_forget_and_resume_without_a_row(tmp_path: Path) -> None:
    entry = Entry(NAME, schedule("daily 09:00"))

    async def scenario(timetable: Timetable) -> None:
        await timetable.plan(entry, at("2027-01-12 08:00"))
        await timetable.forget(NAME)
        assert await stored(timetable) is None
        await timetable.resume(entry, at("2027-01-12 10:00"))
        assert await stored(timetable) == "2027-01-13 09:00"

    with_timetable(tmp_path, scenario)


@pytest.mark.parametrize(
    ("text", "anchor", "first", "end", "expected"),
    [
        pytest.param(
            "daily 09:00",
            None,
            "2027-01-12 09:00",
            "2027-01-14 09:00",
            ["2027-01-12", "2027-01-13"],
            id="daily",
        ),
        pytest.param(
            "biweekly 09:00 monday",
            "2027-02-15",
            "2027-01-18 09:00",
            "2027-02-15 09:00",
            ["2027-01-18", "2027-02-01"],
            id="biweekly",
        ),
        pytest.param(
            "daily 09:00", None, "2027-01-12 09:00", "2027-01-12 09:00", [], id="none"
        ),
    ],
)
def test_runs_between(
    text: str, anchor: str | None, first: str, end: str, expected: list[str]
) -> None:
    runs = runs_between(schedule(text, anchor), at(first), at(end))
    assert [run.astimezone(WARSAW).strftime("%Y-%m-%d") for run in runs] == expected


def test_runs_between_is_bounded() -> None:
    runs = runs_between(schedule("daily 09:00"), at("2027-01-12 09:00"), at("2037-01-12 09:00"))
    assert len(runs) == MISSED_LIMIT + 1


async def progress(timetable: Timetable) -> str | None:
    async with timetable.db.conn.execute(
        "SELECT progress FROM digest_runs WHERE digest = ?", (NAME,)
    ) as cur:
        row = await cur.fetchone()
    assert row is not None
    return None if row[0] is None else str(row[0])


@pytest.mark.parametrize("ending", ["done", "plan", "resume", "changed"])
def test_progress_lives_as_long_as_the_run(tmp_path: Path, ending: str) -> None:
    entry = Entry(NAME, schedule("daily 09:00"))
    changed = Entry(NAME, schedule("daily 10:00"))
    now = "2027-01-13 09:30"

    async def scenario(timetable: Timetable) -> None:
        await timetable.plan(entry, at("2027-01-12 08:00"))
        run = await one_due(timetable, entry, now)
        assert run.first == at("2027-01-12 09:00")
        assert run.progress is None
        await timetable.save_progress(run, "half")
        assert (await one_due(timetable, entry, now)).progress == "half"
        if ending == "done":
            await timetable.done(run)
        elif ending == "plan":
            await timetable.plan(entry, at(now))
        elif ending == "resume":
            await timetable.resume(entry, at(now))
        else:
            await timetable.due([changed], at(now))
            await timetable.save_progress(run, "late")
        assert await progress(timetable) is None

    with_timetable(tmp_path, scenario)


async def covered(timetable: Timetable) -> datetime.datetime | None:
    async with timetable.db.conn.execute(
        "SELECT covered FROM digest_runs WHERE digest = ?", (NAME,)
    ) as cur:
        row = await cur.fetchone()
    if row is None or row[0] is None:
        return None
    return datetime.datetime.fromtimestamp(row[0], tz=datetime.timezone.utc)


@pytest.mark.parametrize("ending", ["done", "plan", "resume", "changed"])
def test_covered_outlives_the_run(tmp_path: Path, ending: str) -> None:
    entry = Entry(NAME, schedule("daily 09:00"))
    changed = Entry(NAME, schedule("daily 10:00"))
    now = "2027-01-13 09:30"

    async def scenario(timetable: Timetable) -> None:
        assert await timetable.due([entry], at("2027-01-12 08:00")) == []
        assert await covered(timetable) is None
        run = await one_due(timetable, entry, now)
        await timetable.save_progress(run, "half")
        assert await covered(timetable) is None
        await timetable.save_progress(run, "half", covered=True)
        assert (await one_due(timetable, entry, now)).covered == run.planned
        await timetable.save_progress(run, "more")
        if ending == "done":
            await timetable.done(run)
        elif ending == "plan":
            await timetable.plan(entry, at(now))
        elif ending == "resume":
            await timetable.resume(entry, at(now))
        else:
            await timetable.due([changed], at(now))
        assert await covered(timetable) == run.planned
        await timetable.forget(NAME)
        assert await covered(timetable) is None

    with_timetable(tmp_path, scenario)


def test_covered_is_set_by_a_plan_and_raised_only_when_known(tmp_path: Path) -> None:
    entry = Entry(NAME, schedule("daily 09:00"))
    early, late = at("2027-01-11 08:00"), at("2027-01-12 08:00")

    async def scenario(timetable: Timetable) -> None:
        # a tick may plan a new digest first
        await timetable.due([entry], late)
        assert not await timetable.raise_covered(NAME, late)
        assert await covered(timetable) is None
        await timetable.plan(entry, late, covered=early)
        assert await covered(timetable) == early
        assert await timetable.raise_covered(NAME, late)
        assert not await timetable.raise_covered(NAME, early)
        assert await covered(timetable) == late

    with_timetable(tmp_path, scenario)
