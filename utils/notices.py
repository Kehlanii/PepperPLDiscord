from __future__ import annotations

import datetime
import logging
from dataclasses import dataclass

import discord

from .config import Config
from .db import Database
from .outbox import Outbox, person
from .source import PepperSource, Problem, SourceStatus, State

logger = logging.getLogger("PepperBot.Notices")

RETRY = datetime.timedelta(hours=6)
DOWN_FOR = datetime.timedelta(hours=3)
END_GIVE_UP = datetime.timedelta(days=2)
NO_OWNER = "the application has no owner"

_SOURCES = {"feed": "feed", "groups": "group feeds"}
_LOSS = {
    "feed": (
        "The bot reads no new deals from the main feed until this ends: alerts and"
        " digests get only the deals of the group feeds."
    ),
    "groups": (
        "Digests go on with the deals already read and, if they have words,"
        " with the main feed. `p group:` has nothing to show."
    ),
}
_PROBLEMS = {
    "blocked": (
        "Pepper refuses the bot. It asks again rarely and does not try to get around it."
    ),
    "unreadable": (
        "Pepper answers, but the bot cannot read the answer."
        " The site has probably changed, then the bot needs an update."
    ),
    "down": "Pepper does not answer or answers with errors. The bot keeps trying.",
}
_ONE_MORE = "You get one more message when it is over."
_MISSED = "Deals that came and went in the meantime were missed."
_UNKNOWN = "unavailable"


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def _local(moment: datetime.datetime) -> str:
    return moment.astimezone(Config.TIMEZONE).strftime("%Y-%m-%d %H:%M")


def _long_enough(status: SourceStatus) -> bool:
    if status.failures < 2:
        return False
    if status.state == "down":
        if status.since is None or status.last_attempt is None:
            return False
        return status.last_attempt - status.since >= DOWN_FOR
    return status.state in ("blocked", "unreadable")


def _owner_id(client: discord.Client) -> int | None:
    application = client.application
    if application is None:
        return None
    if application.team is not None:
        return application.team.owner_id
    return application.owner.id


def _works(key: str) -> str:
    return "works" if key == "feed" else "work"


def _start_embed(key: str, problem: Problem, since: datetime.datetime) -> discord.Embed:
    title = f"⚠️ Pepper: {_SOURCES[key]} {problem} since {_local(since)}"
    description = "\n\n".join((_PROBLEMS[problem], _LOSS[key], _ONE_MORE))
    return discord.Embed(title=title, description=description, color=Config.COLOR_WARNING)


def _end_embed(key: str, row: _Notice) -> discord.Embed:
    was = " and ".join(row.told) or _UNKNOWN
    lines = [f"Was {was} since {_local(row.since)}."]
    if key == "feed":
        lines.append(_MISSED)
    return discord.Embed(
        title=f"✅ Pepper: {_SOURCES[key]} {_works(key)} again",
        description="\n\n".join(lines),
        color=Config.COLOR_SUCCESS,
    )


@dataclass(frozen=True)
class _Notice:
    since: datetime.datetime
    told: tuple[str, ...]


@dataclass(frozen=True)
class _Refused:
    state: State
    first: datetime.datetime
    due: datetime.datetime


def _told(text: str) -> tuple[str, ...]:
    return tuple(part for part in text.split(",") if part)


class Notices:
    def __init__(
        self, client: discord.Client, db: Database, source: PepperSource, outbox: Outbox
    ) -> None:
        self.client = client
        self.db = db
        self.source = source
        self.outbox = outbox
        self._refused: dict[str, _Refused] = {}

    async def check(self) -> None:
        status = await self.source.status()
        for key, seen in (("feed", status.feed), ("groups", status.groups)):
            try:
                await self._check(key, seen)
            except Exception as exc:
                logger.error("Notice check of %s failed: %s", key, exc, exc_info=True)

    async def _check(self, key: str, status: SourceStatus) -> None:
        state = status.state
        if state == "ok":
            row = await self._read(key)
            if row is not None:
                await self._end(key, row)
            return
        if not _long_enough(status):
            return
        refused = self._refused.get(key)
        if refused is not None and refused.state == "ok":
            # the outage goes on, so its end is a new one
            del self._refused[key]
        since = status.since
        assert since is not None
        row = await self._read(key)
        if row is None or (not row.told and row.since != since):
            row = _Notice(since, ())
            await self._store(key, row)
        if state in row.told or self._must_wait(key, state):
            return
        await self._start(key, state, since, row)

    def _must_wait(self, key: str, state: State) -> bool:
        refused = self._refused.get(key)
        return refused is not None and refused.state == state and _now() < refused.due

    def _note_refusal(self, key: str, state: State) -> None:
        now = _now()
        old = self._refused.get(key)
        first = old.first if old is not None and old.state == state else now
        self._refused[key] = _Refused(state, first, now + RETRY)

    async def _start(
        self, key: str, problem: Problem, since: datetime.datetime, row: _Notice
    ) -> None:
        reason = await self._announce(_start_embed(key, problem, since))
        if reason is not None:
            self._note_refusal(key, problem)
            logger.error(
                "Owner not told about %s %s since %s: %s",
                _SOURCES[key], problem, _local(since), reason,
            )
            return
        self._refused.pop(key, None)
        await self._store(key, _Notice(row.since, (*row.told, problem)))

    async def _end(self, key: str, row: _Notice) -> None:
        if self._must_wait(key, "ok"):
            return
        refused = self._refused.get(key)
        if (
            refused is not None
            and refused.state == "ok"
            and _now() - refused.first >= END_GIVE_UP
        ):
            logger.error(
                "Gave up telling the owner that %s %s again since %s",
                _SOURCES[key], _works(key), _local(row.since),
            )
        else:
            reason = await self._announce(_end_embed(key, row))
            if reason is not None:
                self._note_refusal(key, "ok")
                logger.error(
                    "Owner not told that %s %s again since %s: %s",
                    _SOURCES[key], _works(key), _local(row.since), reason,
                )
                return
        self._refused.pop(key, None)
        await self._forget(key)

    async def _announce(self, embed: discord.Embed) -> str | None:
        owner = _owner_id(self.client)
        if owner is None:
            return NO_OWNER
        flushed = await self.outbox.announce(person(owner), embed)
        return flushed.reason

    async def _read(self, key: str) -> _Notice | None:
        async with self.db.conn.execute(
            "SELECT since, told FROM notices WHERE source = ?", (key,)
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        since = datetime.datetime.fromtimestamp(
            float(row["since"]), tz=datetime.timezone.utc
        )
        return _Notice(since, _told(str(row["told"])))

    async def _store(self, key: str, row: _Notice) -> None:
        async with self.db.transaction() as conn:
            await conn.execute(
                "INSERT INTO notices (source, since, told) VALUES (?, ?, ?) "
                "ON CONFLICT(source) DO UPDATE SET since = excluded.since, told = excluded.told",
                (key, row.since.timestamp(), ",".join(row.told)),
            )

    async def _forget(self, key: str) -> None:
        async with self.db.transaction() as conn:
            await conn.execute("DELETE FROM notices WHERE source = ?", (key,))
