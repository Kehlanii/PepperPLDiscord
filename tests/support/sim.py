from __future__ import annotations

import asyncio
import datetime
import importlib
import inspect
import json
import logging
import os
import sys
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from aiohttp.helpers import sentinel
from yarl import URL

from .clock import DEFAULT_START, Busy, Clock, Loop, as_local, real_connect, response
from .discord_api import (
    ADMIN_ROLE_ID,
    ADMIN_USER_ID,
    ALL_PERMS,
    APPLICATION_ID,
    DEALS_CHANNEL_ID,
    GUILD_ID,
    FakeDiscord,
    _channel_payload,
    _member_payload,
    _member_permissions,
    _role_payload,
    _user_payload,
)
from .pepper import FakePepper

ROOT = Path(__file__).resolve().parents[2]
RESERVED_ENV = ("FLIGHT_CHANNEL_ID", "FLIGHT_SCHEDULE_HOUR", "DISCORD_BOT_TOKEN")


def require(condition: object, message: str) -> None:
    if not condition:
        pytest.fail(message)


class _LogHandler(logging.Handler):
    def __init__(self, records: list[logging.LogRecord]) -> None:
        super().__init__(level=logging.INFO)
        self.records = records

    def emit(self, record: logging.LogRecord) -> None:
        if record.levelno >= logging.INFO:
            self.records.append(record)


class _WS:
    async def change_presence(self, **kwargs: Any) -> None:
        return None


def _parse_body(kwargs: dict[str, Any]) -> Any:
    if kwargs.get("json") is not None:
        raw = kwargs["json"]
        if isinstance(raw, (dict, list)):
            return raw
        if isinstance(raw, str):
            try:
                return json.loads(raw)
            except json.JSONDecodeError:
                return None
        return getattr(raw, "_value", None)
    data = kwargs.get("data")
    if data is None:
        return None
    if isinstance(data, (bytes, bytearray)):
        data = data.decode("utf-8")
    if isinstance(data, str):
        try:
            return json.loads(data)
        except json.JSONDecodeError:
            return None
    if isinstance(data, (dict, list)):
        return data
    return getattr(data, "_value", None)


def _build_option(
    definition: dict[str, Any],
    values: dict[str, Any],
    resolved: dict[str, Any],
    admin: bool,
) -> dict[str, Any]:
    name = str(definition["name"])
    option_type = int(definition.get("type", 3))
    value = values[name]
    if option_type == 3:
        return {"name": name, "type": 3, "value": str(value)}
    if option_type == 4:
        return {"name": name, "type": 4, "value": int(value)}
    if option_type == 5:
        return {"name": name, "type": 5, "value": bool(value)}
    if option_type == 10:
        return {"name": name, "type": 10, "value": float(value)}
    if option_type in (6, 7, 8, 9, 11):
        raw_id = getattr(value, "id", value)
        snowflake = str(int(raw_id))
        if option_type == 7:
            payload = _channel_payload(int(raw_id))
            payload["permissions"] = str(_member_permissions(admin).value)
            resolved.setdefault("channels", {})[snowflake] = payload
        elif option_type == 6:
            user_id = int(raw_id)
            resolved.setdefault("users", {})[snowflake] = _user_payload(user_id)
            resolved.setdefault("members", {})[snowflake] = _member_payload(
                user_id, admin=(user_id == ADMIN_USER_ID)
            )
        elif option_type == 8:
            role_id = int(raw_id)
            role_name = "admin" if role_id == ADMIN_ROLE_ID else f"role{role_id}"
            role_perms = 8 if role_id == ADMIN_ROLE_ID else 0
            resolved.setdefault("roles", {})[snowflake] = _role_payload(
                role_id, role_name, role_perms, 0
            )
        elif option_type == 9:
            if int(raw_id) == ADMIN_ROLE_ID:
                resolved.setdefault("roles", {})[snowflake] = _role_payload(
                    ADMIN_ROLE_ID, "admin", 8, 1
                )
            else:
                user_id = int(raw_id)
                resolved.setdefault("users", {})[snowflake] = _user_payload(user_id)
                resolved.setdefault("members", {})[snowflake] = _member_payload(
                    user_id, admin=False
                )
        return {"name": name, "type": option_type, "value": snowflake}
    require(False, f"unsupported option type {option_type} for {name}")
    return {"name": name, "type": option_type, "value": str(value)}


def _build_options(
    definitions: list[dict[str, Any]],
    values: dict[str, Any],
    resolved: dict[str, Any],
    admin: bool,
) -> list[dict[str, Any]]:
    built: list[dict[str, Any]] = []
    for definition in definitions:
        name = str(definition["name"])
        if name not in values or values[name] is None:
            continue
        opt_type = int(definition.get("type", 3))
        if opt_type in (1, 2):
            nested = _build_options(definition.get("options", []) or [], values, resolved, admin)
            built.append({"name": name, "type": opt_type, "options": nested})
        else:
            built.append(_build_option(definition, values, resolved, admin))
    return built


class Sim:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.tmp_path = Path(tmp_path)
        self.monkeypatch = monkeypatch
        self.faults: list[str] = []
        self.env: dict[str, str] = {"FLIGHT_CHANNEL_ID": str(DEALS_CHANNEL_ID)}
        self.app_dir = self.tmp_path / "app"
        self.app_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.app_dir / "pepperbot.db"
        for name in ("bot.py", "utils", "cogs", "migrations"):
            link = self.app_dir / name
            if not link.exists():
                link.symlink_to(ROOT / name)
        self._base_env = {
            key: value for key, value in os.environ.items() if key not in RESERVED_ENV
        }
        self._original_env = dict(os.environ)
        self._original_cwd = os.getcwd()
        self.logs: list[logging.LogRecord] = []
        self._log_handler = _LogHandler(self.logs)
        self._root_logger = logging.getLogger()
        self._old_root_level = self._root_logger.level
        self._root_logger.addHandler(self._log_handler)
        self._root_logger.setLevel(logging.INFO)
        self.site = FakePepper(self)
        self.discord = FakeDiscord(self)
        self._clock: Clock | None = None
        self.bot: Any = None
        self.loop: Loop | None = None
        self.alive = False
        self._crash_pending = False
        self._dead: list[tuple[list[asyncio.Task[Any]], Any, Loop]] = []
        self._sessions: list[aiohttp.ClientSession] = []
        self._patched_http = False
        self._added_path = False
        self._closed = False

    @property
    def now(self) -> datetime.datetime:
        clock = self._clock
        if clock is None:
            pytest.fail("clock has not started")
        return clock.now

    def boot(self, when: str | datetime.datetime | None = None) -> None:
        if self.alive:
            self.kill()
        if self._clock is None:
            boot_at = as_local(when) if when is not None else DEFAULT_START
            self._clock = Clock(self.monkeypatch, boot_at)
            self.site.first_boot = boot_at
            if not self._patched_http:
                self._patched_http = True
                self._install_http()
        elif when is not None:
            self._clock.move_to(as_local(when))
        if not self._added_path:
            self._added_path = True
            self.monkeypatch.syspath_prepend(str(self.app_dir))
        active_tz = os.environ.get("TZ")
        os.environ.clear()
        os.environ.update(self._base_env)
        os.environ.update(self.env)
        if active_tz is not None:
            os.environ["TZ"] = active_tz
            time.tzset()
        self.monkeypatch.chdir(str(self.app_dir))
        self._drop_modules()
        loop = Loop(self._clock)
        asyncio.set_event_loop(loop)
        module = importlib.import_module("bot")
        bot = module.PepperBot()
        self.loop = loop
        self.bot = bot
        self.alive = True
        self._crash_pending = False

        async def start() -> None:
            await bot.login("token")
            bot.ws = _WS()
            state = bot._connection
            state.parse_ready(self.discord.ready_payload())
            if self.discord.guild_available:
                state.parse_guild_create(self.discord.guild_payload())

        self._run_coro(start())
        self._track_sessions(bot)
        self.run_for(seconds=3)

    def _track_sessions(self, bot: Any) -> None:
        http = getattr(bot, "http", None)
        for session in (
            getattr(bot, "session", None),
            getattr(http, "_HTTPClient__session", None),
        ):
            if isinstance(session, aiohttp.ClientSession) and session not in self._sessions:
                self._sessions.append(session)

    def _install_http(self) -> None:
        sim = self

        async def raw_request(
            session: aiohttp.ClientSession,
            method: str,
            url: Any,
            **kwargs: Any,
        ) -> Any:
            return await sim._raw_request(session, method, url, **kwargs)

        self.monkeypatch.setattr(aiohttp.ClientSession, "_request", raw_request)

    def _drop_modules(self) -> None:
        for name in list(sys.modules):
            if name == "bot" or name.split(".")[0] in ("utils", "cogs"):
                del sys.modules[name]

    def crash(self) -> None:
        self._crash_pending = True
        if self.loop is not None:
            self.loop.stop()

    def _run_coro(self, coro: Any) -> Any:
        loop = self.loop
        if loop is None:
            pytest.fail("process has no event loop")
        try:
            return loop.run_until_complete(coro)
        except RuntimeError:
            if self._crash_pending or not self.alive:
                self._finish_death()
                return None
            raise

    def call(self, make_coro: Callable[[Any], Any]) -> Any:
        require(self.alive and self.bot is not None, "process is not alive")
        result = make_coro(self.bot)
        if inspect.isawaitable(result):
            return self._run_coro(result)
        return result

    def run_until(self, when: str | datetime.datetime, fold: int = 0) -> None:
        if not self.alive:
            return
        target = as_local(when, fold)
        current = self.now
        utc = datetime.timezone.utc
        delta = (target.astimezone(utc) - current.astimezone(utc)).total_seconds()
        if delta < -0.01:
            raise ValueError("cannot move the clock backwards")
        if delta <= 0:
            return
        self._run_coro(asyncio.sleep(delta))

    def run_for(self, *, minutes: float = 0, hours: float = 0, seconds: float = 0) -> None:
        if not self.alive:
            return
        total = hours * 3600 + minutes * 60 + seconds
        if total <= 0:
            return
        target = self.now.astimezone(datetime.timezone.utc) + datetime.timedelta(seconds=total)
        self.run_until(target)

    def skip_to(self, when: str | datetime.datetime, fold: int = 0) -> None:
        target = as_local(when, fold)
        if target.timestamp() <= self.now.timestamp():
            raise ValueError("cannot skip to a time that is not later")
        self.kill()
        self.boot(target)

    def say(
        self,
        user_id: int,
        text: str,
        *,
        admin: bool = False,
        channel: int = DEALS_CHANNEL_ID,
    ) -> None:
        require(self.alive and self.bot is not None, "process is not alive")
        payload = self.discord.gateway_message_payload(
            user_id, text, admin=admin, channel_id=channel
        )
        self.bot._connection.parse_message_create(payload)
        self.run_for(seconds=5)

    def slash(
        self,
        user_id: int,
        command: str,
        *,
        admin: bool = False,
        channel: int = DEALS_CHANNEL_ID,
        **options: Any,
    ) -> bool:
        require(self.alive and self.bot is not None, "process is not alive")
        parts = command.split()
        require(bool(parts), "empty slash command")
        top_name = parts[0]
        top = next(
            (entry for entry in self.discord.commands if entry.get("name") == top_name),
            None,
        )
        if top is None:
            pytest.fail(f"unknown slash command: {command}")
        default_permissions = top.get("default_member_permissions")
        if default_permissions:
            needed = int(default_permissions)
            have = _member_permissions(admin).value
            if (have & needed) != needed:
                return False
        resolved: dict[str, Any] = {}
        chain: list[dict[str, Any]] = []
        current = top
        for name in parts[1:]:
            candidates = current.get("options", []) or []
            found = next(
                (
                    option
                    for option in candidates
                    if option.get("name") == name and option.get("type") in (1, 2)
                ),
                None,
            )
            if found is None:
                found = next(
                    (option for option in candidates if option.get("name") == name),
                    None,
                )
            if found is None:
                pytest.fail(f"unknown slash command: {command}")
            chain.append(found)
            current = found
        leaf_definitions = (chain[-1].get("options", []) if chain else top.get("options", [])) or []
        values = dict(options)
        if any(d.get("name") == "channel" for d in leaf_definitions) and "channel" not in values:
            values["channel"] = channel
        built = _build_options(leaf_definitions, values, resolved, admin)
        for node in reversed(chain):
            built = [{"name": node["name"], "type": node.get("type", 1), "options": built}]
        interaction_id = self.discord._new_interaction_id()
        token = f"tok{interaction_id}"
        self.discord.register_interaction(token, channel)
        data: dict[str, Any] = {
            "id": str(top.get("id", "5000")),
            "name": top_name,
            "type": 1,
            "options": built,
        }
        if resolved:
            data["resolved"] = resolved
        payload: dict[str, Any] = {
            "id": str(interaction_id),
            "application_id": str(APPLICATION_ID),
            "type": 2,
            "token": token,
            "version": 1,
            "guild_id": str(GUILD_ID),
            "channel_id": str(channel),
            "channel": _channel_payload(channel),
            "member": _member_payload(user_id, admin=admin),
            "data": data,
            "app_permissions": str(ALL_PERMS.value),
            "locale": "en-US",
            "entitlements": [],
            "authorizing_integration_owners": {"0": str(GUILD_ID)},
            "attachment_size_limit": 8_388_608,
        }
        self.bot._connection.parse_interaction_create(payload)
        self.run_for(seconds=5)
        return True

    def sql(self, query: str, *params: Any) -> list[tuple[Any, ...]]:
        conn = real_connect(f"{self.db_path.as_uri()}?mode=ro", uri=True)
        try:
            cursor = conn.execute(query, params)
            return [tuple(row) for row in cursor.fetchall()]
        finally:
            conn.close()

    def logged(
        self,
        level: int | str,
        *,
        since: int | datetime.datetime | str | None = None,
    ) -> list[logging.LogRecord]:
        threshold = getattr(logging, level.upper()) if isinstance(level, str) else level
        records = self.logs
        if isinstance(since, int):
            records = records[since:]
        elif isinstance(since, (str, datetime.datetime)):
            since_dt = as_local(since)
            records = [r for r in records if r.created >= since_dt.timestamp()]
        return [
            record
            for record in records
            if record.levelno >= threshold and record.name.startswith("PepperBot")
        ]

    def kill(self) -> None:
        if not self.alive and self.loop is None:
            return
        if self.loop is not None and self.loop.is_running():
            self.loop.stop()
        self._finish_death()

    def _stop_aiosqlite(self, conn: Any, loop: Loop) -> None:
        with suppress(Exception):
            if getattr(conn, "_running", False):
                conn._running = False
                future = loop.create_future()
                sentinel = importlib.import_module("aiosqlite.core")._STOP_RUNNING_SENTINEL
                conn._tx.put_nowait((future, lambda: sentinel))
        thread = getattr(conn, "_thread", None)
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.0)
        with suppress(Exception):
            conn._connection = None

    def _close_clock_connections(self) -> None:
        if self._clock is None:
            return
        for conn in self._clock.raw_connections:
            with suppress(Exception):
                conn.close()
        for helper in self._clock.helpers:
            with suppress(Exception):
                helper.close()
        self._clock.raw_connections.clear()
        self._clock.helpers.clear()

    def _finish_death(self) -> None:
        loop = self.loop
        bot = self.bot
        self.alive = False
        self._crash_pending = False
        if loop is None:
            return
        tasks = list(asyncio.all_tasks(loop))
        for task in tasks:
            with suppress(Exception):
                task._log_destroy_pending = False  # type: ignore[attr-defined]
        if self._clock is not None:
            self._clock.busy = Busy()
            for conn in list(self._clock.aio_connections):
                self._stop_aiosqlite(conn, loop)
            self._clock.aio_connections.clear()
        self._close_clock_connections()
        self._dead.append((tasks, bot, loop))
        self.loop = None
        self.bot = None

    async def _raw_request(
        self,
        session: aiohttp.ClientSession,
        method: str,
        url: Any,
        **kwargs: Any,
    ) -> Any:
        if session.closed:
            raise RuntimeError("Session is closed")
        if session not in self._sessions:
            self._sessions.append(session)
        parsed_url = URL(url)
        params = kwargs.get("params")
        if params:
            if isinstance(params, dict):
                params = {key: value for key, value in params.items() if value is not None}
            parsed_url = parsed_url.update_query(params)
        body = _parse_body(kwargs)
        if parsed_url.host == "discord.com":
            status, payload = await self.discord.dispatch(method, parsed_url, body)
            if payload is None:
                data = b""
                headers = {"Content-Type": "text/plain; charset=utf-8"}
            else:
                data = json.dumps(payload).encode("utf-8")
                headers = {"Content-Type": "application/json"}
            return response(session, method, parsed_url, status, data, headers)
        if parsed_url.host == "www.pepper.pl":
            try:
                return await self._pepper_request(session, method, parsed_url, kwargs)
            except (aiohttp.ClientError, asyncio.TimeoutError):
                raise
            except Exception as exc:
                self.faults.append(
                    f"FakePepper error {method} {parsed_url.path}: {type(exc).__name__}: {exc}"
                )
                return response(
                    session,
                    method,
                    parsed_url,
                    500,
                    b"fake site error",
                    {"Content-Type": "text/plain"},
                )
        self.faults.append(f"unknown host: {parsed_url.host} ({method} {parsed_url})")
        return response(
            session,
            method,
            parsed_url,
            404,
            b"unknown host",
            {"Content-Type": "text/plain"},
        )

    async def _pepper_request(
        self,
        session: aiohttp.ClientSession,
        method: str,
        url: URL,
        kwargs: dict[str, Any],
    ) -> Any:
        timeout_kw = kwargs.get("timeout", sentinel)
        follow = bool(kwargs.get("allow_redirects", True))
        history: list[Any] = []
        current_url = url
        hops = 0
        while True:
            status, data, headers = await self.site.handle(
                session, method, current_url, timeout_kw
            )
            result = response(session, method, current_url, status, data, headers)
            if status != 301 or not follow or hops >= 10:
                result._history = tuple(history)  # type: ignore[attr-defined]
                return result
            location = next(
                (value for key, value in headers.items() if key.lower() == "location"),
                None,
            )
            if location is None:
                result._history = tuple(history)  # type: ignore[attr-defined]
                return result
            history.append(result)
            current_url = current_url.join(URL(location))
            hops += 1

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if self.alive or self.loop is not None:
                self.kill()
        finally:
            self._close_dead()
            for session in self._sessions:
                with suppress(Exception):
                    session.detach()
            self._sessions.clear()
            if self._clock is not None:
                self._close_clock_connections()
                self._clock.stop()
            os.environ.clear()
            os.environ.update(self._original_env)
            self._drop_modules()
            self._root_logger.removeHandler(self._log_handler)
            self._root_logger.setLevel(self._old_root_level)
            try:
                self.monkeypatch.undo()
            finally:
                with suppress(OSError):
                    os.chdir(self._original_cwd)

    def _close_dead(self) -> None:
        for tasks, _bot, loop in self._dead:
            for task in tasks:
                if not task.done():
                    with suppress(Exception):
                        task.get_coro().close()
            with suppress(Exception):
                loop.close()
        self._dead.clear()
