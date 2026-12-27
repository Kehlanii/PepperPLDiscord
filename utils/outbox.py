from __future__ import annotations

import asyncio
import datetime
import hashlib
import json
import logging
import re
import time
from collections import defaultdict, deque
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass, fields
from typing import Any

import aiohttp
import discord

from .config import Config
from .db import Database
from .deal import Deal

logger = logging.getLogger("PepperBot.Outbox")

Render = Callable[[list[Deal]], discord.Embed]

MAX_EMBED_LENGTH = 6000
BATCH_SIZE = 10
PERSON_MAX_AGE = datetime.timedelta(days=1)
# our clock and Discord's can differ
LOOKUP_MARGIN = datetime.timedelta(minutes=5)
_CONTENT_CODES = frozenset({20009, 200000, 200001, 240000})
# 400s about the channel or the person, not the message
_RECIPIENT_CODES = frozenset(
    {20016, 20028, 20029, 40004, 40058, 50008, 50024, 50033, 50083, 160005}
)
# discord.py sleeps at least this long before repeating a send after a server error
_RETRY_DELAY = 1.0
_HISTORY_DENIED = "the bot may not read message history"
_UNREADABLE_DEAL = "unreadable stored deal"
_HELD = "older deals wait for the group page"
_QUERY_CHUNK = 500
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
    uncertain: bool = False  # an announcement that may have arrived


@dataclass(frozen=True)
class AgeLimit:
    """A waiting deal is stale when it is older than both moments; hold keeps it for later."""

    posted_before: datetime.datetime
    offered_before: datetime.datetime
    hold: bool = False


@dataclass(frozen=True)
class _Row:
    thread_id: int
    deal: Deal
    nonce: str | None
    state: str = "waiting"
    attempt_at: float | None = None
    offered_at: float | None = None
    reason: str | None = None


@dataclass(frozen=True)
class _Lookup:
    sent: int = 0
    unread: frozenset[int] = frozenset()
    stop: str | None = None
    unknown_channel: bool = False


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


def _message_text(message: discord.Message) -> str:
    parts = [message.content] if message.content else []
    parts.extend(embed_text(embed) for embed in message.embeds)
    return "\n".join(parts)


def _matching(candidates: Sequence[tuple[int, str]], deals: Sequence[Deal]) -> int | None:
    for message_id, text in candidates:
        if all(shows(text, deal) for deal in deals):
            return message_id
    return None


def _own_member_unknown(channel: discord.abc.Messageable) -> bool:
    if not isinstance(channel, (discord.abc.GuildChannel, discord.Thread)):
        return False
    return channel.guild.me is None


def _history_hidden(channel: discord.abc.Messageable) -> bool:
    if not isinstance(channel, (discord.abc.GuildChannel, discord.Thread)):
        return False
    me = channel.guild.me
    if me is None:
        return False
    return not channel.permissions_for(me).read_message_history


def _local(moment: datetime.datetime) -> str:
    return moment.astimezone(Config.TIMEZONE).strftime("%Y-%m-%d %H:%M")


def _stale(row: _Row, limit: AgeLimit) -> bool:
    if row.deal.posted_at >= limit.posted_before:
        return False
    return row.offered_at is None or row.offered_at < limit.offered_before.timestamp()


def _ids(thread_ids: Iterable[int]) -> str:
    return ", ".join(str(thread_id) for thread_id in thread_ids)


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


def _refused(exc: BaseException) -> bool:
    if isinstance(exc, discord.HTTPException):
        return exc.status < 500
    return isinstance(exc, discord.RateLimited)


def _after_retry(exc: BaseException, started: float) -> bool:
    if not isinstance(exc, discord.HTTPException) or exc.status >= 500:
        return False
    return asyncio.get_running_loop().time() - started >= _RETRY_DELAY


def _content_refused(exc: discord.HTTPException) -> bool:
    if exc.status == 400 and exc.code in _RECIPIENT_CODES:
        return False
    return exc.status in (400, 413) or exc.code in _CONTENT_CODES


def _nonce(key: str, ids: list[int]) -> str:
    joined = ",".join(str(thread_id) for thread_id in sorted(ids))
    return hashlib.sha256(f"{key}:{joined}".encode()).hexdigest()[:24]


def _halves(batch: list[_Row]) -> list[list[_Row]]:
    middle = len(batch) // 2
    return [batch[:middle], batch[middle:]]


def _split(
    key: str, batch: list[_Row], count: int, failures: dict[str, int]
) -> list[list[_Row]]:
    """Halve a batch; the halves inherit its failure count."""
    parts = [part for part in _halves(batch) if part]
    if count:
        for part in parts:
            nonce = _nonce(key, [row.thread_id for row in part])
            failures[nonce] = max(count, failures.get(nonce, 0))
    return parts


def _batches(key: str, rows: list[_Row], failures: dict[str, int]) -> deque[list[_Row]]:
    groups: dict[str, list[_Row]] = {}
    for row in rows:
        if row.nonce:
            groups.setdefault(row.nonce, []).append(row)
    ranked: list[tuple[int, list[_Row]]] = []
    for nonce, group in groups.items():
        count = failures.get(nonce, 0)
        # the first failure may be an outage, the second blames the batch
        if count < 2:
            ranked.append((0, group))
        else:
            ranked.extend((count, part) for part in _split(key, group, count, failures))
    rest = [row for row in rows if not row.nonce]
    for start in range(0, len(rest), BATCH_SIZE):
        ranked.append((0, rest[start : start + BATCH_SIZE]))
    ranked.sort(key=lambda item: item[0])
    return deque(batch for _, batch in ranked)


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
        self._failures: dict[str, int] = {}

    async def offer(
        self, recipient: Recipient, deals: Sequence[Deal], *, listed: Collection[int] = ()
    ) -> int:
        """Returns how many of the deals were unknown before; listed ones may have expired."""
        if not deals:
            return 0
        now = time.time()
        records = [
            (recipient.key, deal.thread_id, _encode(deal), now)
            for deal in deals
        ]
        async with self.db.transaction() as conn:
            await conn.executemany(
                "UPDATE deliveries SET offered_at = ? "
                "WHERE recipient = ? AND thread_id = ? AND state IN ('waiting', 'sending')",
                [(now, recipient.key, deal.thread_id) for deal in deals],
            )
            await conn.executemany(
                "UPDATE deliveries SET state = 'waiting', deal = ?, offered_at = ?, "
                "nonce = NULL, attempt_at = NULL, finished_at = NULL, reason = NULL "
                "WHERE recipient = ? AND thread_id = ? AND state = 'expired'",
                [
                    (_encode(deal), now, recipient.key, deal.thread_id)
                    for deal in deals
                    if deal.thread_id in listed
                ],
            )
            cur = await conn.executemany(
                "INSERT INTO deliveries (recipient, thread_id, state, deal, offered_at) "
                "VALUES (?, ?, 'waiting', ?, ?) "
                "ON CONFLICT(recipient, thread_id) DO NOTHING",
                records,
            )
        return cur.rowcount

    async def dismiss(self, recipient: Recipient, deals: Sequence[Deal], reason: str) -> None:
        """Remember deals that must not be sent; offer() revives them only when listed."""
        if not deals:
            return
        now = time.time()
        dropped: list[int] = []
        # a running flush may be about to claim them
        async with self._locks[recipient.key], self.db.transaction() as conn:
            for deal in deals:
                cur = await conn.execute(
                    "UPDATE deliveries SET state = 'expired', finished_at = ?, reason = ? "
                    "WHERE recipient = ? AND thread_id = ? AND state = 'waiting'",
                    (now, reason, recipient.key, deal.thread_id),
                )
                if cur.rowcount:
                    dropped.append(deal.thread_id)
                await conn.execute(
                    "INSERT INTO deliveries "
                    "(recipient, thread_id, state, deal, offered_at, finished_at, reason) "
                    "VALUES (?, ?, 'expired', ?, ?, ?, ?) "
                    "ON CONFLICT(recipient, thread_id) DO NOTHING",
                    (recipient.key, deal.thread_id, _encode(deal), now, now, reason),
                )
        for thread_id in dropped:
            logger.info("deal %d dropped for %s: %s", thread_id, recipient.key, reason)

    async def flush(
        self,
        recipient: Recipient,
        render: Render,
        wanted: Callable[[Deal], bool] | None = None,
        limit: AgeLimit | None = None,
    ) -> Flushed:
        async with self._locks[recipient.key]:
            return await self._flush(recipient, render, wanted, limit)

    async def announce(self, recipient: Recipient, embed: discord.Embed) -> Flushed:
        """Send an embed that shows no deal; the deliveries stay as they are."""
        sending = uncertain = False
        started = 0.0
        async with self._locks[recipient.key]:
            try:
                channel = await self._open_channel(recipient)
                if channel is not None:
                    sending = True
                    started = asyncio.get_running_loop().time()
                    await channel.send(embed=embed)
                    return Flushed()
                reason, unknown = "not a text channel", False
            except Exception as exc:
                reason, unknown = _reason(exc), _unknown_channel(exc)
                uncertain = sending and (
                    not _refused(exc) or _after_retry(exc, started)
                )
        logger.warning("%s: announcement failed: %s", recipient.key, reason)
        return Flushed(reason=reason, unknown_channel=unknown, uncertain=uncertain)

    async def waiting_people(self) -> list[int]:
        async with self.db.conn.execute(
            "SELECT DISTINCT CAST(substr(recipient, 6) AS INTEGER) FROM deliveries "
            "WHERE recipient LIKE 'user:%' AND state IN ('waiting', 'sending') "
            "ORDER BY 1"
        ) as cur:
            rows = await cur.fetchall()
        return [int(row[0]) for row in rows]

    async def states(self, recipient: Recipient, thread_ids: Iterable[int]) -> dict[int, str]:
        ids = [int(thread_id) for thread_id in thread_ids]
        found: dict[int, str] = {}
        for start in range(0, len(ids), _QUERY_CHUNK):
            chunk = json.dumps(ids[start : start + _QUERY_CHUNK])
            async with self.db.conn.execute(
                "SELECT thread_id, state FROM deliveries "
                "WHERE recipient = ? AND thread_id IN (SELECT value FROM json_each(?))",
                (recipient.key, chunk),
            ) as cur:
                rows = await cur.fetchall()
            found.update((int(row["thread_id"]), str(row["state"])) for row in rows)
        return found

    async def _flush(
        self,
        recipient: Recipient,
        render: Render,
        wanted: Callable[[Deal], bool] | None,
        limit: AgeLimit | None,
    ) -> Flushed:
        await self._expire(recipient, "waiting")
        rows = await self._open_rows(recipient.key)
        if not rows:
            return Flushed()
        sent = 0
        unread: frozenset[int] = frozenset()
        channel: discord.abc.Messageable | None = None
        sending = [row for row in rows if row.state == "sending"]
        if sending:
            try:
                channel = await self._open_channel(recipient)
            except (
                discord.DiscordException,
                aiohttp.ClientError,
                OSError,
                asyncio.TimeoutError,
            ) as exc:
                await self._expire(recipient, "sending", unknown=True)
                return await self._stop(recipient, _reason(exc), _unknown_channel(exc), sent=0)
            if channel is None:
                await self._expire(recipient, "sending", unknown=True)
                return await self._stop(recipient, "not a text channel", False, sent=0)
            lookup = await self._look_up(recipient, channel, sending)
            if lookup.stop is not None:
                await self._expire(recipient, "sending", unknown=True)
                return await self._stop(
                    recipient, lookup.stop, lookup.unknown_channel, sent=0
                )
            sent += lookup.sent
            unread = lookup.unread
        await self._expire(recipient, "waiting")
        if limit is not None and not limit.hold:
            await self._expire_stale(recipient, limit, spared=unread)
        if wanted is not None:
            await self._drop(recipient, wanted)
        rows = [row for row in await self._open_rows(recipient.key) if row.state == "waiting"]
        held: str | None = None
        if limit is not None and limit.hold:
            due = [row for row in rows if not _stale(row, limit)]
            if len(due) < len(rows):
                held = _HELD
            rows = due
        if not rows:
            return await self._result(recipient, sent, held, False)
        if channel is None:
            try:
                channel = await self._open_channel(recipient)
            except (
                discord.DiscordException,
                aiohttp.ClientError,
                OSError,
                asyncio.TimeoutError,
            ) as exc:
                return await self._stop(
                    recipient, _reason(exc), _unknown_channel(exc), sent=sent
                )
            if channel is None:
                return await self._stop(recipient, "not a text channel", False, sent=sent)
        queue = _batches(recipient.key, rows, self._failures)
        last_reason: str | None = None
        while queue:
            batch = queue.popleft()
            deals = [row.deal for row in batch]
            embed, problem = _render_batch(render, deals)
            if problem is not None:
                if len(batch) > 1:
                    queue.extendleft(reversed(self._halve(recipient, batch)))
                    continue
                row = batch[0]
                if await self._write_reason(recipient, row.thread_id, problem):
                    logger.warning(
                        "%s: deal %d not sent: %s", recipient.key, row.thread_id, problem
                    )
                last_reason = problem
                continue
            assert embed is not None
            ids = [row.thread_id for row in batch]
            nonce = _nonce(recipient.key, ids)
            await self._claim(recipient, ids, nonce)
            started = asyncio.get_running_loop().time()
            try:
                message = await channel.send(embed=embed, nonce=nonce)
            except discord.HTTPException as exc:
                reason = _reason(exc)
                if exc.status >= 500 or _after_retry(exc, started):
                    # counted, or a bad deal would never leave its batch when answers are slow
                    if exc.status >= 500 or _content_refused(exc):
                        self._count_failure(nonce)
                    await self._note_unknown(recipient, ids, reason)
                    return await self._result(
                        recipient, sent, reason, _unknown_channel(exc)
                    )
                if _content_refused(exc):
                    if len(ids) > 1:
                        await self._release(recipient, ids, None)
                        queue.extendleft(reversed(self._halve(recipient, batch)))
                        continue
                    if await self._release(recipient, ids, reason):
                        logger.warning(
                            "%s: deal %d refused: %s", recipient.key, ids[0], reason
                        )
                    last_reason = reason
                    continue
                await self._release(recipient, ids, None)
                return await self._stop(
                    recipient, reason, _unknown_channel(exc), sent=sent
                )
            except discord.RateLimited as exc:
                # not the batch's fault, but an earlier attempt may have arrived
                reason = _reason(exc)
                await self._note_unknown(recipient, ids, reason)
                return await self._result(recipient, sent, reason, False)
            except Exception as exc:
                reason = _reason(exc)
                self._count_failure(nonce)
                await self._note_unknown(recipient, ids, reason)
                return await self._result(recipient, sent, reason, False)
            await self._mark_sent(recipient, ids, nonce, message.id)
            sent += len(ids)
            logger.info(
                "Sent %d deal(s) to %s in message %d: %s",
                len(ids),
                recipient.key,
                message.id,
                ids,
            )
        return await self._result(recipient, sent, last_reason or held, False)

    def _halve(self, recipient: Recipient, batch: list[_Row]) -> list[list[_Row]]:
        nonce = _nonce(recipient.key, [row.thread_id for row in batch])
        return _split(recipient.key, batch, self._failures.get(nonce, 0), self._failures)

    async def _look_up(
        self, recipient: Recipient, channel: discord.abc.Messageable, rows: list[_Row]
    ) -> _Lookup:
        groups: dict[str, list[_Row]] = {}
        for row in rows:
            groups.setdefault(row.nonce or "", []).append(row)
        if _history_hidden(channel):
            return await self._unreadable(recipient, groups, _HISTORY_DENIED)
        earliest = min(row.attempt_at or 0.0 for row in rows)
        after = datetime.datetime.fromtimestamp(
            earliest - LOOKUP_MARGIN.total_seconds(), tz=datetime.timezone.utc
        )
        try:
            messages = [
                message
                async for message in channel.history(
                    limit=500, after=after, oldest_first=True
                )
            ]
        except discord.HTTPException as exc:
            reason = _reason(exc)
            if exc.status in (403, 404):
                return await self._unreadable(recipient, groups, reason)
            return _Lookup(stop=reason, unknown_channel=_unknown_channel(exc))
        except Exception as exc:
            return _Lookup(stop=_reason(exc))
        if not messages and _own_member_unknown(channel):
            return await self._unreadable(recipient, groups, _HISTORY_DENIED)
        candidates = await self._not_taken(recipient, self._candidates(messages))
        sent = 0
        for nonce, group in groups.items():
            ids = [row.thread_id for row in group]
            found = _matching(candidates, [row.deal for row in group])
            if found is None:
                await self._unclaim(recipient, ids, forget_attempt=True)
                logger.info(
                    "%s: deal(s) %s not found in the history, sending again",
                    recipient.key,
                    _ids(ids),
                )
                continue
            await self._mark_sent(recipient, ids, nonce, found)
            sent += len(ids)
            logger.info(
                "Deal(s) %s of %s arrived in message %d",
                _ids(ids),
                recipient.key,
                found,
            )
        return _Lookup(sent=sent)

    def _candidates(self, messages: Sequence[discord.Message]) -> list[tuple[int, str]]:
        me = self.client.user
        if me is None:
            return []
        found: list[tuple[int, str]] = []
        for message in messages:
            if message.author.id != me.id:
                continue
            if message.type is not discord.MessageType.default:
                continue
            if message.reference is not None or message.webhook_id is not None:
                continue
            found.append((message.id, _message_text(message)))
        return found

    async def _not_taken(
        self, recipient: Recipient, candidates: list[tuple[int, str]]
    ) -> list[tuple[int, str]]:
        if not candidates:
            return []
        ids = json.dumps([message_id for message_id, _ in candidates])
        async with self.db.conn.execute(
            "SELECT message_id FROM deliveries "
            "WHERE recipient != ? AND message_id IN (SELECT value FROM json_each(?))",
            (recipient.key, ids),
        ) as cur:
            taken = {row[0] for row in await cur.fetchall()}
        return [candidate for candidate in candidates if candidate[0] not in taken]

    async def _unreadable(
        self, recipient: Recipient, groups: dict[str, list[_Row]], why: str
    ) -> _Lookup:
        ids = [row.thread_id for group in groups.values() for row in group]
        await self._unclaim(recipient, ids)
        logger.warning(
            "History of %s cannot be read: %s; deal(s) %s are sent again and may be shown twice",
            recipient.key,
            why,
            _ids(ids),
        )
        return _Lookup(unread=frozenset(ids))

    async def _unclaim(
        self, recipient: Recipient, ids: list[int], *, forget_attempt: bool = False
    ) -> None:
        async with self.db.transaction() as conn:
            for thread_id in ids:
                await conn.execute(
                    "UPDATE deliveries SET state = 'waiting', "
                    "attempt_at = CASE WHEN ? THEN NULL ELSE attempt_at END "
                    "WHERE recipient = ? AND thread_id = ? AND state = 'sending'",
                    (forget_attempt, recipient.key, thread_id),
                )

    async def _expire(
        self, recipient: Recipient, state: str, *, unknown: bool = False
    ) -> None:
        if recipient.user_id is None:
            return
        now = time.time()
        oldest = now - PERSON_MAX_AGE.total_seconds()
        async with self.db.conn.execute(
            "SELECT thread_id, deal, reason, nonce FROM deliveries "
            "WHERE recipient = ? AND state = ? ORDER BY rowid",
            (recipient.key, state),
        ) as cur:
            rows = await cur.fetchall()
        expired: list[tuple[int, str]] = []
        for row in rows:
            thread_id = int(row["thread_id"])
            deal = await self._stored_deal(recipient.key, thread_id, str(row["deal"]))
            if deal is not None and deal.posted_at.timestamp() <= oldest:
                why = row["reason"] or ("interrupted" if row["nonce"] else "never tried")
                expired.append((thread_id, why))
        if not expired:
            return
        async with self.db.transaction() as conn:
            for thread_id, _why in expired:
                await conn.execute(
                    "UPDATE deliveries SET state = 'expired', finished_at = ? "
                    "WHERE recipient = ? AND thread_id = ? AND state = ?",
                    (now, recipient.key, thread_id, state),
                )
        for thread_id, why in expired:
            logger.info(
                "deal %d expired for %s: not delivered within 24 hours of posting, %s%s",
                thread_id,
                recipient.key,
                why,
                ", it is unknown whether the message arrived" if unknown else "",
            )

    async def _expire_stale(
        self, recipient: Recipient, limit: AgeLimit, *, spared: frozenset[int]
    ) -> None:
        stale = [
            row
            for row in await self._open_rows(recipient.key)
            if row.state == "waiting" and row.thread_id not in spared and _stale(row, limit)
        ]
        if not stale:
            return
        now = time.time()
        expired: list[_Row] = []
        async with self.db.transaction() as conn:
            for row in stale:
                # offer() takes no lock: the deal may have been offered again since the read
                cur = await conn.execute(
                    "UPDATE deliveries SET state = 'expired', finished_at = ? "
                    "WHERE recipient = ? AND thread_id = ? AND state = 'waiting' "
                    "AND offered_at IS ?",
                    (now, recipient.key, row.thread_id, row.offered_at),
                )
                if cur.rowcount:
                    expired.append(row)
        for row in expired:
            logger.info(
                "deal %d expired for %s: posted before %s and no longer offered, %s",
                row.thread_id,
                recipient.key,
                _local(limit.posted_before),
                row.reason or "never tried",
            )

    async def _drop(self, recipient: Recipient, wanted: Callable[[Deal], bool]) -> None:
        rows = await self._open_rows(recipient.key)
        dropped = [
            row.thread_id
            for row in rows
            if row.state == "waiting" and not wanted(row.deal)
        ]
        if not dropped:
            return
        async with self.db.transaction() as conn:
            for thread_id in dropped:
                await conn.execute(
                    "DELETE FROM deliveries WHERE recipient = ? AND thread_id = ? "
                    "AND state = 'waiting'",
                    (recipient.key, thread_id),
                )
        for thread_id in dropped:
            logger.info(
                "deal %d dropped for %s: nobody asks for it any more",
                thread_id,
                recipient.key,
            )

    async def _open_rows(self, key: str) -> list[_Row]:
        async with self.db.conn.execute(
            "SELECT thread_id, deal, nonce, state, attempt_at, offered_at, reason "
            "FROM deliveries "
            "WHERE recipient = ? AND state IN ('waiting', 'sending') ORDER BY rowid",
            (key,),
        ) as cur:
            rows = await cur.fetchall()
        found: list[_Row] = []
        for row in rows:
            thread_id = int(row["thread_id"])
            deal = await self._stored_deal(key, thread_id, str(row["deal"]))
            if deal is not None:
                found.append(
                    _Row(
                        thread_id,
                        deal,
                        row["nonce"],
                        str(row["state"]),
                        row["attempt_at"],
                        row["offered_at"],
                        row["reason"],
                    )
                )
        return found

    async def _stored_deal(self, key: str, thread_id: int, raw: str) -> Deal | None:
        try:
            return _decode(raw)
        except Exception:
            async with self.db.transaction() as conn:
                cur = await conn.execute(
                    "UPDATE deliveries SET state = 'expired', finished_at = ?, reason = ? "
                    "WHERE recipient = ? AND thread_id = ? AND state IN ('waiting', 'sending')",
                    (time.time(), _UNREADABLE_DEAL, key, thread_id),
                )
            if cur.rowcount:
                logger.error("%s: deal %d expired: %s", key, thread_id, _UNREADABLE_DEAL)
            return None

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

    async def _mark_sent(
        self, recipient: Recipient, ids: list[int], nonce: str, message_id: int
    ) -> None:
        now = time.time()
        async with self.db.transaction() as conn:
            for thread_id in ids:
                await conn.execute(
                    "UPDATE deliveries SET state = 'sent', message_id = ?, finished_at = ?, "
                    "reason = NULL WHERE recipient = ? AND thread_id = ?",
                    (message_id, now, recipient.key, thread_id),
                )
        self._failures.pop(nonce, None)

    async def _release(
        self, recipient: Recipient, ids: list[int], reason: str | None
    ) -> bool:
        changed = False
        async with self.db.transaction() as conn:
            for thread_id in ids:
                async with conn.execute(
                    "SELECT reason FROM deliveries WHERE recipient = ? AND thread_id = ?",
                    (recipient.key, thread_id),
                ) as cur:
                    row = await cur.fetchone()
                previous = row["reason"] if row is not None else None
                await conn.execute(
                    "UPDATE deliveries SET state = 'waiting', nonce = NULL, "
                    "attempt_at = NULL, reason = COALESCE(?, reason) "
                    "WHERE recipient = ? AND thread_id = ?",
                    (reason, recipient.key, thread_id),
                )
                if reason is not None and previous != reason:
                    changed = True
        return changed

    async def _write_reason(self, recipient: Recipient, thread_id: int, reason: str) -> bool:
        async with self.db.transaction() as conn:
            cur = await conn.execute(
                "UPDATE deliveries SET reason = ? "
                "WHERE recipient = ? AND thread_id = ? AND state = 'waiting' "
                "AND reason IS NOT ?",
                (reason, recipient.key, thread_id, reason),
            )
            return cur.rowcount > 0

    def _count_failure(self, nonce: str) -> None:
        self._failures[nonce] = self._failures.get(nonce, 0) + 1

    async def _note_unknown(self, recipient: Recipient, ids: list[int], reason: str) -> None:
        logger.warning(
            "%s: outcome is unknown for deal(s) %s: %s",
            recipient.key,
            _ids(ids),
            reason,
        )
        async with self.db.transaction() as conn:
            await conn.executemany(
                "UPDATE deliveries SET reason = ? WHERE recipient = ? AND thread_id = ?",
                [(reason, recipient.key, thread_id) for thread_id in ids],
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
