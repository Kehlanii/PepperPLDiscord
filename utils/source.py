import asyncio
import datetime
import email.utils
import logging
import math
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from typing import Any, Literal, cast
from urllib.parse import urljoin, urlsplit

import aiohttp

from .config import Config
from .db import Database
from .deal import Deal
from .source_parsers import BotCheck, Parsed, Unreadable, parse_feed, parse_page

logger = logging.getLogger("PepperBot.Source")

Problem = Literal["blocked", "unreadable", "down"]
State = Literal["ok", "blocked", "unreadable", "down"]

REQUEST_GAP = 3.0
_EARLY_TURN_SECONDS = 60.0
_MAX_REDIRECTS = 3
_MAX_RETRY_AFTER = 30.0 * 24 * 3600
_FEED_KEEP = 60.0 * 24 * 3600
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_BLOCKED_STATUSES = frozenset({401, 403, 429, 451})
_DOWN_ESCALATE = 3.0 * 3600
_REUSE_ANSWER = 300.0
# after a block, a refused group leaves the first request to the others
_REFUSED_TURN = 20.0 * 60
_GROUP_SLUG = re.compile(r"[a-z0-9-]+")

HEADERS = {
    "User-Agent": Config.USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "pl,en-US;q=0.7,en;q=0.3",
    "Referer": f"{Config.BASE_URL}/",
}


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def _from_stamp(stamp: float) -> datetime.datetime:
    return datetime.datetime.fromtimestamp(stamp, tz=datetime.timezone.utc)


def _stamp_or_none(stamp: float | None) -> datetime.datetime | None:
    return None if stamp is None else _from_stamp(stamp)


def _float_or_none(value: Any) -> float | None:
    return None if value is None else float(value)


def _local(moment: datetime.datetime) -> str:
    return moment.astimezone(Config.TIMEZONE).strftime("%Y-%m-%d %H:%M")


class SourceUnavailable(Exception):
    def __init__(self, source: str, problem: Problem, since: datetime.datetime) -> None:
        self.source = source
        self.problem = problem
        self.since = since
        super().__init__(f"{source} {problem} since {_local(since)}")


class UnknownGroup(LookupError):
    """Pepper has no such group."""


@dataclass(frozen=True)
class SourceStatus:
    state: State
    since: datetime.datetime | None
    failures: int
    last_read: datetime.datetime | None
    next_attempt: datetime.datetime | None
    last_attempt: datetime.datetime | None = None


@dataclass(frozen=True)
class Status:
    feed: SourceStatus
    groups: SourceStatus
    pages: SourceStatus


class RequestGate:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._last_end: float | None = None

    @asynccontextmanager
    async def turn(self) -> AsyncIterator[None]:
        async with self._lock:
            if self._last_end is not None:
                delay = self._last_end + REQUEST_GAP - asyncio.get_running_loop().time()
                if delay > 0:
                    await asyncio.sleep(delay)
            try:
                yield
            finally:
                self._last_end = asyncio.get_running_loop().time()


@dataclass(frozen=True)
class _Source:
    key: str
    name: str
    pacing: tuple[float, ...]


_FEED = _Source(key="feed", name="feed", pacing=(3600.0,))
_GROUPS = _Source(key="groups", name="group feeds", pacing=(3600.0,))
_PAGES = _Source(
    key="pages", name="front page", pacing=(3600.0, 6 * 3600.0, 24 * 3600.0)
)


@dataclass(frozen=True)
class _Row:
    state: State
    since: float
    failures: int
    next_attempt: float | None
    last_attempt: float
    last_read: float | None


@dataclass(frozen=True)
class _Answer:
    state: State
    sent_at: float
    at: float
    reason: str = ""
    retry_after: float = 0.0
    parsed: Parsed | None = None


@dataclass(frozen=True)
class _Reply:
    status: int
    headers: Mapping[str, str]
    body: str
    sent_at: float


_Parser = Callable[[str], Parsed]
_Store = Callable[[Parsed, float, "_Row | None"], Awaitable[None]]


def _retry_after(header: str | None, at: float) -> float:
    text = (header or "").strip()
    try:
        seconds = float(text)
    except ValueError:
        try:
            moment = email.utils.parsedate_to_datetime(text)
            if moment is None:
                return 0.0
            moment = moment.replace(tzinfo=moment.tzinfo or datetime.timezone.utc)
            return max(0.0, min(moment.timestamp() - at, _MAX_RETRY_AFTER))
        except (TypeError, ValueError, OverflowError):
            return 0.0
    if not math.isfinite(seconds) or seconds < 0:
        return 0.0
    return min(seconds, _MAX_RETRY_AFTER)


def _error_reason(exc: BaseException) -> str:
    return str(exc) or type(exc).__name__


def _next_row(source: _Source, old: _Row | None, answer: _Answer) -> _Row:
    if answer.state == "down" and old is not None and old.state == "blocked":
        return replace(old, last_attempt=answer.at)
    ok = answer.state == "ok"
    if old is not None and old.state == answer.state:
        since = old.since
        failures = 0 if ok else old.failures + 1
    else:
        since = answer.sent_at if ok else answer.at
        failures = 0 if ok else 1
    next_attempt = None
    if answer.state == "blocked":
        step = source.pacing[min(failures, len(source.pacing)) - 1]
        next_attempt = answer.at + max(step, answer.retry_after)
    return _Row(
        state=answer.state, since=since, failures=failures,
        next_attempt=next_attempt, last_attempt=answer.at,
        last_read=answer.sent_at if ok else (old.last_read if old is not None else None),
    )


def _report(source: _Source, old: _Row | None, row: _Row, answer: _Answer) -> None:
    name = source.name
    if answer.state == "ok":
        if old is not None and old.state != "ok":
            since = _local(_from_stamp(old.since))
            logger.info("%s readable again after being %s since %s", name, old.state, since)
        return
    if answer.state == "blocked":
        assert row.next_attempt is not None
        logger.error(
            "%s blocked: %s, blocked since %s, next attempt %s",
            name, answer.reason, _local(_from_stamp(row.since)),
            _local(_from_stamp(row.next_attempt)),
        )
        return
    if answer.state == "unreadable":
        logger.error("%s unreadable: %s", name, answer.reason)
        return
    escalated = (
        old is not None
        and old.state != "blocked"
        and old.last_attempt - row.since < _DOWN_ESCALATE <= answer.at - row.since
    )
    if escalated:
        logger.error("%s down since %s: %s", name, _local(_from_stamp(row.since)), answer.reason)
    else:
        logger.warning("%s down: %s", name, answer.reason)


def _judge(reply: _Reply, at: float, retry_after: float) -> _Answer | None:
    """The answer when status and headers settle it; None to read the body or a redirect."""
    headers = reply.headers
    location = headers.get("Location")
    if (headers.get("cf-mitigated") or "").strip().lower() == "challenge":
        return _Answer("blocked", reply.sent_at, at, "bot check", retry_after)
    if reply.status in _BLOCKED_STATUSES:
        return _Answer("blocked", reply.sent_at, at, f"HTTP {reply.status}", retry_after)
    if reply.status == 200 or (reply.status in _REDIRECT_STATUSES and location is not None):
        return None
    return _Answer("down", reply.sent_at, at, f"HTTP {reply.status}")


def _parse_answer(parse: _Parser, reply: _Reply, at: float, retry_after: float) -> _Answer:
    try:
        parsed = parse(reply.body)
    except BotCheck:
        return _Answer("blocked", reply.sent_at, at, "bot check", retry_after)
    except Unreadable as exc:
        return _Answer("unreadable", reply.sent_at, at, str(exc))
    except Exception as exc:
        return _Answer("unreadable", reply.sent_at, at, f"{type(exc).__name__}: {exc}")
    return _Answer("ok", reply.sent_at, at, parsed=parsed)


class PepperSource:
    def __init__(self, session: aiohttp.ClientSession, db: Database) -> None:
        self.session = session
        self.db = db
        self.gate = RequestGate()
        self.first_poll = asyncio.Event()
        self._locks = {key: asyncio.Lock() for key in ("feed", "groups", "pages")}
        self._kept: dict[str, tuple[float, Parsed | SourceUnavailable | UnknownGroup]] = {}
        self._failed: dict[str, str | None] = {"feed": None, "groups": None, "pages": None}
        self._refused_groups: set[str] = set()

    async def new_deals(
        self, max_age: datetime.timedelta = datetime.timedelta(days=1)
    ) -> list[Deal]:
        try:
            await self._ask(_FEED, Config.FEED_URL, parse_feed, self._store_feed)
            return await self.kept_deals(max_age)
        finally:
            self.first_poll.set()

    async def group(
        self,
        slug: str,
        *,
        for_digest: bool = False,
        ask_blocked: bool = False,
        others: Collection[str] = (),
    ) -> list[Deal]:
        """`others` are the groups that also wait for a request."""
        if _GROUP_SLUG.fullmatch(slug) is None:
            raise UnknownGroup(slug)
        known = await self._known_group(slug)

        def parse_group(text: str) -> Parsed:
            return parse_feed(text, allow_empty=not known)

        store = self._group_store(slug) if for_digest else None
        url = Config.GROUP_URL_TEMPLATE.format(slug)
        rivals = {Config.GROUP_URL_TEMPLATE.format(other) for other in others} - {url}
        parsed = await self._ask(
            _GROUPS,
            url,
            parse_group,
            store,
            for_command=not for_digest,
            ask_blocked=ask_blocked,
            group=True,
            gives_way=bool(rivals) and (
                url == self._failed["groups"]
                or (url in self._refused_groups and bool(rivals - self._refused_groups))
            ),
        )
        return list(parsed.deals)

    async def _known_group(self, slug: str) -> bool:
        async with self.db.conn.execute(
            "SELECT 1 FROM group_deals WHERE slug = ? LIMIT 1", (slug,)
        ) as cursor:
            return await cursor.fetchone() is not None

    def _group_store(self, slug: str) -> _Store:
        async def store(parsed: Parsed, sent_stamp: float, old: _Row | None) -> None:
            await self._store_group(slug, parsed, sent_stamp)

        return store

    async def front_page(self) -> list[Deal]:
        parsed = await self._ask(
            _PAGES, Config.BASE_URL, parse_page, for_command=True, ask_blocked=False
        )
        return list(parsed.deals)

    async def kept_deals(
        self, max_age: datetime.timedelta = datetime.timedelta(days=1)
    ) -> list[Deal]:
        cutoff = (_now() - max_age).timestamp()
        async with self.db.conn.execute(
            "SELECT thread_id, title, link, posted_at, price, merchant, description,"
            " picture, category FROM feed_deals WHERE posted_at >= ?"
            " ORDER BY posted_at DESC, thread_id DESC",
            (cutoff,),
        ) as cursor:
            rows = await cursor.fetchall()
        return [self._deal_from_row(row) for row in rows]

    async def kept_group(self, slug: str, since: datetime.datetime) -> list[Deal]:
        async with self.db.conn.execute(
            "SELECT f.thread_id, f.title, f.link, f.posted_at, f.price, f.merchant,"
            " f.description, f.picture, f.category"
            " FROM group_deals AS g JOIN feed_deals AS f ON f.thread_id = g.thread_id"
            " WHERE g.slug = ? AND f.posted_at >= ?"
            " ORDER BY f.posted_at DESC, f.thread_id DESC",
            (slug, since.timestamp()),
        ) as cursor:
            rows = await cursor.fetchall()
        return [self._deal_from_row(row) for row in rows]

    async def group_read_at(self, slug: str) -> datetime.datetime | None:
        async with self.db.conn.execute(
            "SELECT last_read FROM group_feeds WHERE slug = ?", (slug,)
        ) as cursor:
            row = await cursor.fetchone()
        return None if row is None else _from_stamp(float(row["last_read"]))

    @staticmethod
    def _deal_from_row(row: Any) -> Deal:
        return Deal(
            thread_id=int(row["thread_id"]), title=row["title"], link=row["link"],
            posted_at=_from_stamp(float(row["posted_at"])), price=row["price"],
            merchant=row["merchant"], description=row["description"],
            picture=row["picture"], category=row["category"],
        )

    async def status(self) -> Status:
        return Status(
            feed=await self._status("feed"),
            groups=await self._status("groups"),
            pages=await self._status("pages"),
        )

    async def _status(self, key: str) -> SourceStatus:
        row = await self._read_row(key)
        if row is None:
            return SourceStatus(
                state="ok", since=None, failures=0, last_read=None, next_attempt=None
            )
        return SourceStatus(
            state=row.state, since=_from_stamp(row.since), failures=row.failures,
            last_read=_stamp_or_none(row.last_read),
            next_attempt=_stamp_or_none(row.next_attempt),
            last_attempt=_from_stamp(row.last_attempt),
        )

    async def _ask(
        self,
        source: _Source,
        url: str,
        parse: _Parser,
        store: _Store | None = None,
        *,
        for_command: bool = False,
        ask_blocked: bool = True,
        group: bool = False,
        gives_way: bool = False,
    ) -> Parsed:
        kept = self._kept_answer(url) if for_command else None
        if kept is not None:
            return kept
        # before the lock too: a command must not queue behind a waiting digest
        await self._wait_or_refuse(
            source, await self._read_row(source.key), ask_blocked=ask_blocked,
            gives_way=gives_way,
        )
        async with self._locks[source.key]:
            kept = self._kept_answer(url) if for_command else None
            if kept is not None:
                return kept
            old = await self._read_row(source.key)
            await self._wait_or_refuse(
                source, old, ask_blocked=ask_blocked,
                gives_way=gives_way,
            )
            try:
                answer = await self._fetch(url, parse, group=group)
            except UnknownGroup as exc:
                self._keep_answer(url, exc)
                raise
            if answer.state == "ok" and answer.parsed is not None and answer.parsed.skipped:
                logger.warning(
                    "%s skipped %d deals: %s",
                    source.name, len(answer.parsed.skipped), "; ".join(answer.parsed.skipped),
                )
            row = _next_row(source, old, answer)
            if source is not _FEED:
                # one odd answer asked again and again does not make the source fail
                repeated = for_command and url == self._failed[source.key]
                if repeated and old is not None and old.state == answer.state != "blocked":
                    row = replace(row, failures=old.failures)
                self._failed[source.key] = None if answer.state == "ok" else url
                if answer.parsed is not None:
                    self._keep_answer(url, answer.parsed)
            if source is _GROUPS:
                if answer.state == "blocked":
                    self._refused_groups.add(url)
                elif answer.state == "ok":
                    self._refused_groups.clear()
            async with self.db.transaction():
                if answer.state == "ok" and store is not None and answer.parsed is not None:
                    await store(answer.parsed, answer.sent_at, old)
                await self._write_row(source.key, row)
            _report(source, old, row, answer)
            if answer.state != "ok":
                error = SourceUnavailable(
                    source.name, cast(Problem, row.state), _from_stamp(row.since)
                )
                if source is not _FEED and answer.state != "blocked":
                    self._keep_answer(url, error)
                raise error
            if answer.parsed is None:
                raise RuntimeError("readable answer without deals")
            return answer.parsed

    def _kept_answer(self, url: str) -> Parsed | None:
        entry = self._kept.get(url)
        if entry is None:
            return None
        stamp, kept = entry
        if asyncio.get_running_loop().time() - stamp >= _REUSE_ANSWER:
            return None
        if isinstance(kept, Parsed):
            return kept
        raise kept.with_traceback(None)

    def _keep_answer(self, url: str, kept: Parsed | SourceUnavailable | UnknownGroup) -> None:
        now = asyncio.get_running_loop().time()
        cutoff = now - _REUSE_ANSWER
        self._kept = {key: entry for key, entry in self._kept.items() if entry[0] > cutoff}
        self._kept[url] = (now, kept)

    async def _wait_or_refuse(
        self, source: _Source, row: _Row | None, *, ask_blocked: bool, gives_way: bool
    ) -> None:
        if row is None or row.state != "blocked" or row.next_attempt is None:
            return
        wait = row.next_attempt - _now().timestamp()
        if gives_way and wait > -_REFUSED_TURN:
            raise SourceUnavailable(source.name, "blocked", _from_stamp(row.since))
        if wait <= 0:
            return
        if not ask_blocked or wait > _EARLY_TURN_SECONDS:
            raise SourceUnavailable(source.name, "blocked", _from_stamp(row.since))
        await asyncio.sleep(wait)

    async def _fetch(
        self, url: str, parse: _Parser, *, group: bool = False
    ) -> _Answer:
        base_host = urlsplit(Config.BASE_URL).hostname
        reply: _Reply | None = None
        at = _now().timestamp()
        for _ in range(_MAX_REDIRECTS + 1):
            try:
                reply = await self._get(url)
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, LookupError) as exc:
                at = _now().timestamp()
                return _Answer("down", at, at, _error_reason(exc))
            at = _now().timestamp()
            retry_after = _retry_after(reply.headers.get("Retry-After"), at)
            answer = _judge(reply, at, retry_after)
            if answer is not None:
                if group and answer.state == "down" and reply.status in (404, 410):
                    raise UnknownGroup(url)
                return answer
            if reply.status == 200:
                return _parse_answer(parse, reply, at, retry_after)
            try:
                target = urljoin(url, reply.headers.get("Location") or "")
                host = urlsplit(target).hostname
            except ValueError:
                return _Answer("blocked", reply.sent_at, at, "redirect elsewhere", retry_after)
            if host != base_host:
                return _Answer("blocked", reply.sent_at, at, "redirect elsewhere", retry_after)
            if group and not urlsplit(target).path.startswith("/rss/grupa/"):
                raise UnknownGroup(url)
            url = target
        assert reply is not None
        return _Answer("down", reply.sent_at, at, f"HTTP {reply.status} too many redirects")

    async def _get(self, url: str) -> _Reply:
        async with self.gate.turn():
            sent_at = _now().timestamp()
            async with self.session.get(url, headers=HEADERS, allow_redirects=False) as response:
                status = response.status
                headers = response.headers
                body = ""
                if status == 200:
                    body = (await response.read()).decode("utf-8", errors="replace")
                return _Reply(status, headers, body, sent_at)

    async def _read_row(self, key: str) -> _Row | None:
        async with self.db.conn.execute(
            "SELECT state, since, failures, next_attempt, last_attempt, last_read"
            " FROM source_state WHERE source = ?",
            (key,),
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        return _Row(
            state=row["state"],
            since=float(row["since"]),
            failures=int(row["failures"]),
            next_attempt=_float_or_none(row["next_attempt"]),
            last_attempt=float(row["last_attempt"]),
            last_read=_float_or_none(row["last_read"]),
        )

    async def _write_row(self, key: str, row: _Row) -> None:
        await self.db.conn.execute(
            """INSERT INTO source_state
                   (source, state, since, failures, next_attempt, last_attempt, last_read)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(source) DO UPDATE SET
                   state = excluded.state, since = excluded.since,
                   failures = excluded.failures, next_attempt = excluded.next_attempt,
                   last_attempt = excluded.last_attempt, last_read = excluded.last_read""",
            (key, row.state, row.since, row.failures, row.next_attempt,
             row.last_attempt, row.last_read),
        )

    @staticmethod
    def _deal_row(deal: Deal, sent_stamp: float) -> tuple[Any, ...]:
        return (
            deal.thread_id, deal.title, deal.link,
            min(deal.posted_at.timestamp(), sent_stamp),
            deal.price, deal.merchant, deal.description, deal.picture,
            deal.category, sent_stamp,
        )

    async def _store_feed(self, parsed: Parsed, sent_stamp: float, old: _Row | None) -> None:
        if old is not None and old.last_read is not None:
            await self._warn_about_gap(old.last_read, sent_stamp, parsed.deals)
        await self.db.conn.execute(
            "DELETE FROM feed_deals WHERE seen_at < ?", (sent_stamp - _FEED_KEEP,)
        )
        before = await self._count_deals()
        await self.db.conn.executemany(
            """INSERT INTO feed_deals
                   (thread_id, title, link, posted_at, price, merchant, description,
                    picture, category, seen_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(thread_id) DO UPDATE SET
                   title = excluded.title, link = excluded.link,
                   posted_at = excluded.posted_at, price = excluded.price,
                   merchant = excluded.merchant, description = excluded.description,
                   picture = excluded.picture, category = excluded.category,
                   seen_at = excluded.seen_at""",
            [self._deal_row(deal, sent_stamp) for deal in parsed.deals],
        )
        added = await self._count_deals() - before
        logger.info("feed read %d deals, %d new", len(parsed.deals), added)

    async def _store_group(self, slug: str, parsed: Parsed, sent_stamp: float) -> None:
        async with self.db.conn.execute(
            "SELECT last_read FROM group_feeds WHERE slug = ?", (slug,)
        ) as cursor:
            feed_row = await cursor.fetchone()
        last_read = None if feed_row is None else float(feed_row["last_read"])
        async with self.db.conn.execute(
            "SELECT thread_id FROM group_deals WHERE slug = ?", (slug,)
        ) as cursor:
            previous = {int(row["thread_id"]) for row in await cursor.fetchall()}
        if last_read is not None and previous and not previous & {
            d.thread_id for d in parsed.deals
        }:
            logger.warning(
                "group feed %s gap: no deal from the read at %s is in the read at %s;"
                " deals may have been missed",
                slug, _local(_from_stamp(last_read)), _local(_from_stamp(sent_stamp)),
            )
        await self.db.conn.executemany(
            """INSERT INTO feed_deals
                   (thread_id, title, link, posted_at, price, merchant, description,
                    picture, category, seen_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(thread_id) DO NOTHING""",
            [self._deal_row(deal, sent_stamp) for deal in parsed.deals],
        )
        await self.db.conn.executemany(
            "INSERT INTO group_deals (slug, thread_id) VALUES (?, ?)"
            " ON CONFLICT(slug, thread_id) DO NOTHING",
            [(slug, deal.thread_id) for deal in parsed.deals],
        )
        await self.db.conn.execute(
            "DELETE FROM group_deals WHERE NOT EXISTS"
            " (SELECT 1 FROM feed_deals WHERE feed_deals.thread_id = group_deals.thread_id)"
        )
        await self.db.conn.execute(
            "INSERT INTO group_feeds (slug, last_read) VALUES (?, ?)"
            " ON CONFLICT(slug) DO UPDATE SET last_read = excluded.last_read",
            (slug, sent_stamp),
        )

    async def _count_deals(self) -> int:
        async with self.db.conn.execute("SELECT COUNT(*) FROM feed_deals") as cursor:
            row = await cursor.fetchone()
        return 0 if row is None else int(row[0])

    async def _warn_about_gap(self, last_read: float, sent_stamp: float, deals: list[Deal]) -> None:
        async with self.db.conn.execute(
            "SELECT thread_id FROM feed_deals WHERE seen_at = ?", (last_read,)
        ) as cursor:
            previous = {int(row["thread_id"]) for row in await cursor.fetchall()}
        if previous and not previous & {deal.thread_id for deal in deals}:
            logger.warning(
                "feed gap: no deal from the poll at %s is in the poll at %s;"
                " deals may have been missed",
                _local(_from_stamp(last_read)), _local(_from_stamp(sent_stamp)),
            )
