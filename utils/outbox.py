from __future__ import annotations

import asyncio
import datetime
import hashlib
import json
import logging
import re
import time
from collections import defaultdict, deque
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, fields
from typing import Any

import aiohttp
import discord

from .db import Database
from .deal import Deal

logger = logging.getLogger("PepperBot.Outbox")

Render = Callable[[list[Deal]], discord.Embed]

MAX_EMBED_LENGTH = 6000
BATCH_SIZE = 10
_REQUIRED_FIELDS = frozenset({"thread_id", "title", "link", "posted_at", "description"})
_OPTIONAL_FIELDS = tuple(f.name for f in fields(Deal) if f.name not in _REQUIRED_FIELDS)


@dataclass(frozen=True)
class Recipient:
    key: str
    user_id: int | None = None
    channel_id: int | None = None


def person(user_id: int) -> Recipient:
    return Recipient(key=f"user:{user_id}", user_id=user_id)


def digest(name: str, channel_id: int) -> Recipient:
    return Recipient(key=name, channel_id=channel_id)


@dataclass(frozen=True)
class Flushed:
    sent: int = 0
    waiting: int = 0
    reason: str | None = None
    unknown_channel: bool = False


@dataclass(frozen=True)
class _Row:
    thread_id: int
    deal: Deal
    nonce: str | None


def embed_text(embed: discord.Embed) -> str:
    parts: list[str] = []
    for value in (embed.title, embed.description, embed.url):
        if isinstance(value, str) and value:
            parts.append(value)
    footer = getattr(embed.footer, "text", None)
    if isinstance(footer, str) and footer:
        parts.append(footer)
    for field in embed.fields:
        name = getattr(field, "name", None)
        value = getattr(field, "value", None)
        if isinstance(name, str) and name:
            parts.append(name)
        if isinstance(value, str) and value:
            parts.append(value)
    return "\n".join(parts)


def shows(text: str, deal: Deal) -> bool:
    if deal.link and deal.link in text:
        return True
    return re.search(rf"(?<!\d){deal.thread_id}(?!\d)", text) is not None


def _encode(deal: Deal) -> str:
    data: dict[str, Any] = {
        field.name: getattr(deal, field.name)
        for field in fields(Deal)
        if field.name != "description"
    }
    data["posted_at"] = deal.posted_at.timestamp()
    return json.dumps(data)


def _decode(raw: str) -> Deal:
    data: dict[str, Any] = json.loads(raw)
    extras = {name: data[name] for name in _OPTIONAL_FIELDS if name in data}
    return Deal(
        thread_id=int(data["thread_id"]),
        title=str(data["title"]),
        link=str(data["link"]),
        posted_at=datetime.datetime.fromtimestamp(
            float(data["posted_at"]), tz=datetime.timezone.utc
        ),
        **extras,
    )


def _reason(exc: BaseException) -> str:
    if isinstance(exc, discord.HTTPException):
        summary = f"HTTP {exc.status} ({exc.code})"
        return f"{summary}: {exc.text}" if exc.text else summary
    return f"{type(exc).__name__}: {exc}"


def _unknown_channel(exc: BaseException) -> bool:
    return isinstance(exc, discord.HTTPException) and exc.code == 10003


def _nonce(key: str, ids: list[int]) -> str:
    joined = ",".join(str(thread_id) for thread_id in sorted(ids))
    return hashlib.sha256(f"{key}:{joined}".encode()).hexdigest()[:24]


def _halves(batch: list[_Row]) -> list[list[_Row]]:
    middle = len(batch) // 2
    return [batch[:middle], batch[middle:]]


def _batches(rows: list[_Row]) -> deque[list[_Row]]:
    queue: deque[list[_Row]] = deque()
    groups: dict[str, list[_Row]] = {}
    for row in rows:
        if row.nonce:
            groups.setdefault(row.nonce, []).append(row)
    for group in groups.values():
        queue.append(group)
    rest = [row for row in rows if not row.nonce]
    for start in range(0, len(rest), BATCH_SIZE):
        queue.append(rest[start : start + BATCH_SIZE])
    return queue


def _render_batch(
    render: Render, deals: list[Deal]
) -> tuple[discord.Embed | None, str | None]:
    try:
        embed = render(deals)
    except Exception as exc:
        return None, f"render failed: {type(exc).__name__}: {exc}"
    try:
        length = len(embed)
        text = embed_text(embed)
    except Exception as exc:
        return None, f"unreadable embed: {type(exc).__name__}: {exc}"
    if length > MAX_EMBED_LENGTH:
        return None, f"embed too long: {length} characters"
    missing = [deal.thread_id for deal in deals if not shows(text, deal)]
    if missing:
        listed = ", ".join(str(thread_id) for thread_id in missing)
        return None, f"embed does not show deal(s) {listed}"
    return embed, None


class Outbox:
    def __init__(self, client: discord.Client, db: Database) -> None:
        self.client = client
        self.db = db
        self._locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    async def offer(self, recipient: Recipient, deals: Sequence[Deal]) -> None:
        if not deals:
            return
        now = time.time()
        records = [
            (recipient.key, deal.thread_id, _encode(deal), now)
            for deal in deals
        ]
        async with self.db.transaction() as conn:
            await conn.executemany(
                "INSERT INTO deliveries (recipient, thread_id, state, deal, offered_at) "
                "VALUES (?, ?, 'waiting', ?, ?) "
                "ON CONFLICT(recipient, thread_id) DO NOTHING",
                records,
            )

    async def flush(self, recipient: Recipient, render: Render) -> Flushed:
        async with self._locks[recipient.key]:
            return await self._flush(recipient, render)

    async def delivered(self, recipient: Recipient, thread_ids: Iterable[int]) -> set[int]:
        found: set[int] = set()
        for thread_id in thread_ids:
            async with self.db.conn.execute(
                "SELECT 1 FROM deliveries "
                "WHERE recipient = ? AND state = 'sent' AND thread_id = ?",
                (recipient.key, int(thread_id)),
            ) as cur:
                if await cur.fetchone() is not None:
                    found.add(int(thread_id))
        return found

    async def _flush(self, recipient: Recipient, render: Render) -> Flushed:
        rows = await self._open_rows(recipient.key)
        if not rows:
            return Flushed()
        try:
            channel = await self._open_channel(recipient)
        except (
            discord.DiscordException,
            aiohttp.ClientError,
            OSError,
            asyncio.TimeoutError,
        ) as exc:
            return await self._stop(recipient, _reason(exc), _unknown_channel(exc), sent=0)
        if channel is None:
            return await self._stop(recipient, "not a text channel", False, sent=0)
        await self._reclaim_unknown(recipient)
        queue = _batches(rows)
        sent = 0
        last_reason: str | None = None
        while queue:
            batch = queue.popleft()
            deals = [row.deal for row in batch]
            embed, problem = _render_batch(render, deals)
            if problem is not None:
                if len(batch) > 1:
                    queue.extendleft(reversed(_halves(batch)))
                    continue
                row = batch[0]
                await self._write_reason(recipient, row.thread_id, problem)
                logger.warning(
                    "%s: deal %d not sent: %s", recipient.key, row.thread_id, problem
                )
                last_reason = problem
                continue
            assert embed is not None
            ids = [row.thread_id for row in batch]
            nonce = _nonce(recipient.key, ids)
            await self._claim(recipient, ids, nonce)
            try:
                message = await channel.send(embed=embed, nonce=nonce)
            except discord.HTTPException as exc:
                reason = _reason(exc)
                if exc.status >= 500:
                    self._warn_unknown(recipient, ids, reason)
                    return await self._result(
                        recipient, sent, reason, _unknown_channel(exc)
                    )
                if exc.code == 50035:
                    await self._release(recipient, ids, reason)
                    if len(ids) > 1:
                        queue.extendleft(reversed(_halves(batch)))
                        continue
                    logger.warning(
                        "%s: deal %d refused: %s", recipient.key, ids[0], reason
                    )
                    last_reason = reason
                    continue
                await self._release(recipient, ids, None)
                return await self._stop(
                    recipient, reason, _unknown_channel(exc), sent=sent
                )
            except Exception as exc:
                reason = _reason(exc)
                self._warn_unknown(recipient, ids, reason)
                return await self._result(recipient, sent, reason, False)
            await self._mark_sent(recipient, ids, message.id)
            sent += len(ids)
            logger.info(
                "Sent %d deal(s) to %s in message %d: %s",
                len(ids),
                recipient.key,
                message.id,
                ids,
            )
        return await self._result(recipient, sent, last_reason, False)

    async def _open_rows(self, key: str) -> list[_Row]:
        async with self.db.conn.execute(
            "SELECT thread_id, deal, nonce FROM deliveries "
            "WHERE recipient = ? AND state IN ('waiting', 'sending') ORDER BY rowid",
            (key,),
        ) as cur:
            rows = await cur.fetchall()
        return [
            _Row(int(row["thread_id"]), _decode(str(row["deal"])), row["nonce"])
            for row in rows
        ]

    async def _open_channel(self, recipient: Recipient) -> discord.abc.Messageable | None:
        channel: object
        if recipient.user_id is not None:
            channel = await self.client.create_dm(discord.Object(recipient.user_id))
        elif recipient.channel_id is not None:
            channel = self.client.get_channel(recipient.channel_id)
            if channel is None:
                channel = await self.client.fetch_channel(recipient.channel_id)
        else:
            return None
        if isinstance(channel, discord.abc.Messageable):
            return channel
        return None

    async def _reclaim_unknown(self, recipient: Recipient) -> None:
        async with self.db.transaction() as conn:
            await conn.execute(
                "UPDATE deliveries SET state = 'waiting' "
                "WHERE recipient = ? AND state = 'sending'",
                (recipient.key,),
            )

    async def _claim(self, recipient: Recipient, ids: list[int], nonce: str) -> None:
        now = time.time()
        async with self.db.transaction() as conn:
            claimed = 0
            for thread_id in ids:
                cur = await conn.execute(
                    "UPDATE deliveries SET "
                    "attempt_at = CASE WHEN nonce = ? AND attempt_at IS NOT NULL "
                    "THEN attempt_at ELSE ? END, "
                    "state = 'sending', nonce = ? "
                    "WHERE recipient = ? AND state = 'waiting' AND thread_id = ?",
                    (nonce, now, nonce, recipient.key, thread_id),
                )
                claimed += cur.rowcount
            if claimed != len(ids):
                raise RuntimeError(
                    f"claimed {claimed} of {len(ids)} deal(s) for {recipient.key}"
                )

    async def _mark_sent(self, recipient: Recipient, ids: list[int], message_id: int) -> None:
        now = time.time()
        async with self.db.transaction() as conn:
            for thread_id in ids:
                await conn.execute(
                    "UPDATE deliveries SET state = 'sent', message_id = ?, finished_at = ?, "
                    "reason = NULL WHERE recipient = ? AND thread_id = ?",
                    (message_id, now, recipient.key, thread_id),
                )

    async def _release(
        self, recipient: Recipient, ids: list[int], reason: str | None
    ) -> None:
        async with self.db.transaction() as conn:
            for thread_id in ids:
                await conn.execute(
                    "UPDATE deliveries SET state = 'waiting', nonce = NULL, "
                    "attempt_at = NULL, reason = COALESCE(?, reason) "
                    "WHERE recipient = ? AND thread_id = ?",
                    (reason, recipient.key, thread_id),
                )

    async def _write_reason(self, recipient: Recipient, thread_id: int, reason: str) -> None:
        async with self.db.transaction() as conn:
            await conn.execute(
                "UPDATE deliveries SET reason = ? "
                "WHERE recipient = ? AND thread_id = ? AND state = 'waiting'",
                (reason, recipient.key, thread_id),
            )

    def _warn_unknown(self, recipient: Recipient, ids: list[int], reason: str) -> None:
        listed = ", ".join(str(thread_id) for thread_id in ids)
        logger.warning(
            "%s: outcome is unknown for deal(s) %s: %s", recipient.key, listed, reason
        )

    async def _stop(
        self,
        recipient: Recipient,
        reason: str,
        unknown_channel: bool,
        sent: int,
    ) -> Flushed:
        async with self.db.transaction() as conn:
            cur = await conn.execute(
                "UPDATE deliveries SET reason = ? "
                "WHERE recipient = ? AND state = 'waiting' AND reason IS NOT ?",
                (reason, recipient.key, reason),
            )
            changed = cur.rowcount
        if changed:
            logger.warning(
                "%s: %d deal(s) waiting: %s",
                recipient.key,
                await self._waiting_count(recipient),
                reason,
            )
        return await self._result(recipient, sent, reason, unknown_channel)

    async def _result(
        self,
        recipient: Recipient,
        sent: int,
        reason: str | None,
        unknown_channel: bool,
    ) -> Flushed:
        return Flushed(
            sent=sent,
            waiting=await self._open_count(recipient),
            reason=reason,
            unknown_channel=unknown_channel,
        )

    async def _waiting_count(self, recipient: Recipient) -> int:
        async with self.db.conn.execute(
            "SELECT COUNT(*) FROM deliveries WHERE recipient = ? AND state = 'waiting'",
            (recipient.key,),
        ) as cur:
            row = await cur.fetchone()
        return int(row[0]) if row is not None else 0

    async def _open_count(self, recipient: Recipient) -> int:
        async with self.db.conn.execute(
            "SELECT COUNT(*) FROM deliveries "
            "WHERE recipient = ? AND state IN ('waiting', 'sending')",
            (recipient.key,),
        ) as cur:
            row = await cur.fetchone()
        return int(row[0]) if row is not None else 0
