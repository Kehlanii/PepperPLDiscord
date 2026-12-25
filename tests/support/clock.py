from __future__ import annotations

import asyncio
import datetime
import selectors
import sqlite3
from http import HTTPStatus
from typing import Any
from zoneinfo import ZoneInfo

import aiohttp
import aiosqlite
import pytest
import time_machine
from aiohttp.client_reqrep import ClientResponse, RequestInfo
from aiohttp.helpers import TimerNoop
from multidict import CIMultiDict, CIMultiDictProxy
from yarl import URL

WARSAW = ZoneInfo("Europe/Warsaw")
DEFAULT_START = datetime.datetime(2027, 1, 5, 8, 50, tzinfo=WARSAW)
MAX_STEPS = 3_000_000
ZERO_TIMEOUT_ADVANCE = 0.00001
LATE_WAKEUP = 0.001

real_connect = sqlite3.connect
_ORIG_EXECUTE = aiosqlite.core.Connection._execute
_ORIG_CONNECT = aiosqlite.core.Connection._connect


def local(text: str, fold: int = 0) -> datetime.datetime:
    parsed = datetime.datetime.fromisoformat(text)
    return parsed.replace(tzinfo=WARSAW, fold=fold)


def as_local(when: str | datetime.datetime, fold: int = 0) -> datetime.datetime:
    if isinstance(when, str):
        return local(when, fold)
    if when.tzinfo is None:
        return when.replace(tzinfo=WARSAW, fold=fold)
    return when.astimezone(WARSAW)


def response(
    session: aiohttp.ClientSession,
    method: str,
    url: URL,
    status: int,
    body: bytes,
    ctype: str,
) -> ClientResponse:
    loop = asyncio.get_running_loop()
    hdrs = CIMultiDictProxy(CIMultiDict({"Content-Type": ctype}))
    info = RequestInfo(url, method, hdrs, url)
    result = ClientResponse(
        method,
        url,
        writer=None,
        continue100=None,
        timer=TimerNoop(),
        request_info=info,
        traces=[],
        loop=loop,
        session=session,
    )
    try:
        reason = HTTPStatus(status).phrase
    except ValueError:
        reason = "unknown"
    result.status = status
    result.reason = reason
    result._headers = hdrs
    result._raw_headers = tuple((k.encode(), v.encode()) for k, v in hdrs.items())
    result._body = body
    return result


class Busy:
    def __init__(self) -> None:
        self.count = 0


class Clock:
    def __init__(self, monkeypatch: pytest.MonkeyPatch, start: datetime.datetime) -> None:
        self.monkeypatch = monkeypatch
        self.mono = 0.0
        self.busy = Busy()
        self.raw_connections: list[sqlite3.Connection] = []
        self.helpers: list[sqlite3.Connection] = []
        self.aio_connections: list[aiosqlite.Connection] = []
        self._travel = time_machine.travel(start, tick=False)
        self._co = self._travel.start()
        self._stopped = False
        self._patch()

    @property
    def now(self) -> datetime.datetime:
        return datetime.datetime.now(WARSAW)

    def advance(self, seconds: float) -> None:
        self.mono += seconds
        if seconds:
            self._co.shift(seconds)

    def move_to(self, when: datetime.datetime) -> None:
        target = as_local(when)
        current = self.now
        utc = datetime.timezone.utc
        delta = (target.astimezone(utc) - current.astimezone(utc)).total_seconds()
        if delta < 0:
            raise ValueError("cannot move the clock backwards")
        if delta:
            self.mono += delta
            self._co.shift(delta)

    def stop(self) -> None:
        if not self._stopped:
            self._stopped = True
            self._travel.stop()

    def _patch(self) -> None:
        self.monkeypatch.setattr(sqlite3, "connect", self._connect)

        clock = self

        async def wrapped_execute(conn: aiosqlite.Connection, *args: Any, **kwargs: Any) -> Any:
            busy = clock.busy
            busy.count += 1
            try:
                return await _ORIG_EXECUTE(conn, *args, **kwargs)
            finally:
                busy.count -= 1

        async def wrapped_connect(conn: aiosqlite.Connection) -> aiosqlite.Connection:
            busy = clock.busy
            busy.count += 1
            try:
                connected = await _ORIG_CONNECT(conn)
            finally:
                busy.count -= 1
            clock.aio_connections.append(conn)
            return connected

        self.monkeypatch.setattr(aiosqlite.core.Connection, "_execute", wrapped_execute)
        self.monkeypatch.setattr(aiosqlite.core.Connection, "_connect", wrapped_connect)

    def _connect(self, database: str | Any, **kwargs: Any) -> sqlite3.Connection:
        options = dict(kwargs)
        options["check_same_thread"] = False
        conn: sqlite3.Connection = real_connect(database, **options)
        helper = real_connect(":memory:", check_same_thread=False)

        def make(name: str) -> Any:
            def fake(*args: Any) -> Any:
                now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
                values = [
                    now if isinstance(arg, str) and arg.lower() == "now" else arg
                    for arg in (args or ("now",))
                ]
                placeholders = ",".join("?" * len(values))
                row = helper.execute(f"SELECT {name}({placeholders})", values).fetchone()
                return row[0]

            return fake

        for name in ("datetime", "date", "time", "julianday", "unixepoch", "strftime"):
            conn.create_function(name, -1, make(name))
        for name, target in (
            ("current_timestamp", "datetime"),
            ("current_date", "date"),
            ("current_time", "time"),
        ):
            conn.create_function(name, 0, make(target))
        self.raw_connections.append(conn)
        self.helpers.append(helper)
        return conn


class Selector(selectors.DefaultSelector):
    def __init__(self, clock: Clock) -> None:
        super().__init__()
        self.clock = clock
        self.steps = 0

    def select(self, timeout: float | None = None) -> list[tuple[selectors.SelectorKey, Any]]:
        self.steps += 1
        if self.steps > MAX_STEPS:
            raise RuntimeError("too many event loop steps")
        if timeout is not None and timeout <= 0:
            self.clock.advance(ZERO_TIMEOUT_ADVANCE)
            return super().select(0)
        if self.clock.busy.count:
            events = super().select(5)
            if not events:
                raise RuntimeError("sqlite worker thread stuck")
            return events
        if timeout is None:
            raise RuntimeError("nothing scheduled in the event loop")
        self.clock.advance(timeout + LATE_WAKEUP)
        return super().select(0)


class Loop(asyncio.SelectorEventLoop):
    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        super().__init__(Selector(clock))

    def time(self) -> float:
        return self.clock.mono
