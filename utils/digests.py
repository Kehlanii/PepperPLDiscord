from __future__ import annotations

import datetime
import json
import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

import discord

from .config import Config
from .db import Database
from .deal import Deal
from .digest_content import (
    Filters,
    choose,
    digest_embed,
    flight_embed,
    group_note,
    noted_outage,
    nothing_embed,
    outage,
    unknown_group_note,
)
from .outbox import AgeLimit, Flushed, Outbox, Recipient, digest
from .source import PepperSource, SourceUnavailable, UnknownGroup
from .timetable import (
    MISSED_LIMIT,
    PERIODS,
    Entry,
    Run,
    Schedule,
    Timetable,
    next_run,
    runs_between,
)
from .words import DigestWords, words_for

logger = logging.getLogger("PepperBot.Digests")

FLIGHT_SLUG = "bilety-lotnicze"
RETRY_AFTER = datetime.timedelta(minutes=15)
GROUP_EVERY = datetime.timedelta(hours=3)
GROUP_SLOW_RETRY = datetime.timedelta(hours=1)
_FEED_SLACK = datetime.timedelta(minutes=20)
_STALE_AFTER = datetime.timedelta(days=7)
_DAY = datetime.timedelta(days=1)


def _key(category_id: int) -> str:
    return f"category:{category_id}"


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def _moment(stamp: float) -> datetime.datetime:
    return datetime.datetime.fromtimestamp(stamp, tz=datetime.timezone.utc)


def _local(moment: datetime.datetime) -> str:
    return moment.astimezone(Config.TIMEZONE).strftime("%Y-%m-%d %H:%M")


def _utc(text: str | None) -> datetime.datetime | None:
    try:
        parsed = datetime.datetime.strptime(text or "", "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return None
    return parsed.replace(tzinfo=datetime.timezone.utc)


@dataclass(frozen=True)
class Digest(ABC):
    """What a run needs to know; the parts that need a stored row do nothing here."""

    key: str
    slug: str
    channel_id: int
    schedule: Schedule
    words: DigestWords | None
    filters: Filters

    @property
    def last_run(self) -> datetime.datetime | None:
        return None

    @property
    def created(self) -> datetime.datetime | None:
        return None

    @property
    def channel_problem(self) -> str:
        return f"Channel {self.channel_id} missing for {self.slug}"

    @abstractmethod
    def embed(self, deals: list[Deal], note: str | None) -> discord.Embed: ...

    def nothing(self, note: str) -> discord.Embed:
        return nothing_embed({"slug": self.slug}, note)

    async def is_active(self, db: Database) -> bool:
        return True

    async def finished(self, db: Database) -> None:
        return None

    async def disable(self, db: Database) -> None:
        return None

    @property
    def recipient(self) -> Recipient:
        return digest(self.key, self.channel_id)

    @property
    def entry(self) -> Entry:
        return Entry(self.key, self.schedule, self.last_run)

    @property
    def period(self) -> datetime.timedelta:
        return PERIODS[self.schedule.kind]

    @property
    def reach(self) -> datetime.timedelta:
        """How far back a run looks when nothing better is known."""
        return max(_STALE_AFTER, self.period + _DAY)

    @property
    def stale_after(self) -> datetime.timedelta:
        return max(_STALE_AFTER, 2 * self.period + _DAY)

    def feed_start(
        self, planned: datetime.datetime, covered: datetime.datetime | None
    ) -> datetime.datetime:
        if covered is not None:
            return covered - _DAY
        start = planned - self.reach
        return start if self.created is None else max(start, self.created - self.period)

    def reaching_back(self, now: datetime.datetime, periods: int = 1) -> datetime.datetime:
        """The covered time that lets the next run reach back so many periods from now."""
        return now - periods * self.period + _DAY


@dataclass(frozen=True)
class CategoryDigest(Digest):
    config: dict[str, Any]

    @property
    def last_run(self) -> datetime.datetime | None:
        return _utc(self.config.get("last_run"))

    @property
    def created(self) -> datetime.datetime | None:
        return _utc(self.config.get("created_at"))

    def embed(self, deals: list[Deal], note: str | None) -> discord.Embed:
        return digest_embed(self.config, deals, note)

    def nothing(self, note: str) -> discord.Embed:
        return nothing_embed(self.config, note)

    async def is_active(self, db: Database) -> bool:
        async with db.conn.execute(
            "SELECT 1 FROM category_configs WHERE id = ? AND status = 'active'",
            (self.config["id"],),
        ) as cur:
            return await cur.fetchone() is not None

    async def finished(self, db: Database) -> None:
        await db.update_category_last_run(self.config["id"])

    async def disable(self, db: Database) -> None:
        await db.update_category_status(self.config["guild_id"], self.slug, "disabled")


@dataclass(frozen=True)
class FlightDigest(Digest):
    @classmethod
    def configured(cls) -> FlightDigest | None:
        """The digest of the settings; None when one of them cannot be used."""
        channel_id, hour = Config.FLIGHT_CHANNEL_ID, Config.FLIGHT_SCHEDULE_HOUR
        if channel_id is None or hour is None:
            return None
        return cls(
            # the history of the old bot is stored under this key
            "flights",
            FLIGHT_SLUG,
            channel_id,
            Schedule("daily", hour, 0),
            words_for(FLIGHT_SLUG, None),
            Filters(0, None),
        )

    @property
    def channel_problem(self) -> str:
        return f"Flight channel {self.channel_id} not found"

    def embed(self, deals: list[Deal], note: str | None) -> discord.Embed:
        return flight_embed(deals, note, self.schedule.hour)


@dataclass(frozen=True)
class Preview:
    deals: list[Deal]
    note: str | None = None
    problem: str | None = None  # why there is no group feed


def _channel_id(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"missing_channel: {value!r}")
    return value


@dataclass
class _Try:
    planned: datetime.datetime
    group_done: bool = False
    group_after: datetime.datetime | None = None
    feed_done: bool = False
    words: str | None = None
    note: str | None = None
    sent: int = 0
    announced: bool = False
    announce: bool = False
    missing_channel: int | None = None  # the channel already reported in this run
    reason: str | None = None
    next_try: datetime.datetime | None = None  # not stored: a restart may send at once

    @classmethod
    def loads(cls, text: str) -> _Try:
        try:
            data = json.loads(text)
            group_after = data["group_after"]
            return cls(
                planned=_moment(data["planned"]),
                group_done=bool(data["group_done"]),
                group_after=None if group_after is None else _moment(group_after),
                feed_done=bool(data["feed_done"]),
                words=None if data.get("words") is None else str(data["words"]),
                note=None if data["note"] is None else str(data["note"]),
                sent=int(data["sent"]),
                announced=bool(data.get("announced")),
                announce=bool(data.get("announce")),
                missing_channel=_channel_id(data.get("missing_channel")),
                reason=data["reason"],
            )
        except (
            KeyError, TypeError, ValueError, OverflowError, OSError, RecursionError,
        ) as exc:
            raise ValueError(f"{type(exc).__name__}: {exc}") from exc

    def dumps(self) -> str:
        return json.dumps(
            {
                "planned": self.planned.timestamp(),
                "group_done": self.group_done,
                "group_after": None if self.group_after is None else self.group_after.timestamp(),
                "feed_done": self.feed_done,
                "words": self.words,
                "note": self.note,
                "sent": self.sent,
                "announced": self.announced,
                "announce": self.announce,
                "missing_channel": self.missing_channel,
                "reason": self.reason,
            }
        )

    def asks_group(self, item: Digest, now: datetime.datetime) -> bool:
        return not self.group_done and (
            self.group_after is None or self.group_after <= now
        )

    def collects(self, item: Digest, now: datetime.datetime) -> bool:
        return not (self.group_done and self.feed_done) or self.asks_group(item, now)

    def missing(self) -> list[str]:
        """What the run has not read yet, for the log."""
        parts: list[str] = []
        if not self.group_done:
            parts.append("group feed not read" if self.note is None else _group_reason(self.note))
        if not self.feed_done:
            parts.append(f"feed not read since {_local(self.planned - _FEED_SLACK)}")
        return parts


def _group_reason(note: str) -> str:
    text = noted_outage(note)
    head, since, _ = text.partition(" since ")
    if not since:
        return f"group feed unknown: {text[0].lower()}{text[1:]}"
    state = head.removeprefix("Group feeds ")
    return f"group feed {state}: {text[0].lower()}{text[1:]}"


class Digests:
    def __init__(self, db: Database, source: PepperSource, outbox: Outbox) -> None:
        self.db = db
        self.source = source
        self.outbox = outbox
        self.timetable = Timetable(db)
        self._flights = FlightDigest.configured()
        self._tries: dict[str, _Try] = {}
        self._broken: set[str] = set()
        self._stuck: set[str] = set()
        self._words: dict[str, tuple[str | None, DigestWords | None]] = {}
        # what the latest run of each digest refused: (thread id, reason)
        self._refused: dict[str, tuple[datetime.datetime, set[tuple[int, str]]]] = {}
        self._group_retry: dict[str, datetime.datetime] = {}
        self._slugs: set[str] = set()

    async def start(self) -> None:
        """Plan the digests that have no row yet."""
        digests = await self._active()
        await self.timetable.due([item.entry for item in digests.values()], _now())

    async def run_due(self) -> None:
        while True:
            # asked again each time, so a later digest does not wait behind a queue
            digests = await self._active()
            now = _now()
            runs = await self.timetable.due([item.entry for item in digests.values()], now)
            tries = await self._current_tries(runs, digests, now)
            runs = [run for run in runs if run.name in tries]
            picked = self._pick(runs, digests, tries, now)
            if picked is None:
                # also while a run waits for Discord, or its group feed would overflow
                busy = {
                    digests[run.name].slug for run in runs if not tries[run.name].group_done
                }
                await self._refresh_group(digests, now, busy)
                return
            await self._work(picked, digests[picked.name], tries[picked.name], now)

    async def _refresh_group(
        self, digests: dict[str, Digest], now: datetime.datetime, busy: set[str]
    ) -> None:
        slugs = dict.fromkeys(item.slug for item in digests.values())
        candidates: list[tuple[float, str]] = []
        for slug in slugs:
            if slug in busy:
                continue
            retry = self._group_retry.get(slug)
            if retry is not None and retry > now:
                continue
            read_at = await self.source.group_read_at(slug)
            if read_at is not None and now - read_at < GROUP_EVERY:
                continue
            candidates.append((0.0 if read_at is None else read_at.timestamp(), slug))
        if not candidates:
            return
        _, slug = min(candidates)
        try:
            await self._read_group(slug)
        except (SourceUnavailable, UnknownGroup):
            pass
        except Exception as exc:
            logger.error(
                "group feed %s could not be read between runs: %s", slug, exc, exc_info=True
            )

    async def _read_group(self, slug: str, *, ask_blocked: bool = False) -> None:
        try:
            await self.source.group(
                slug, for_digest=True, ask_blocked=ask_blocked, others=self._slugs
            )
        except UnknownGroup:
            self._group_retry[slug] = _now() + GROUP_EVERY
            raise
        except SourceUnavailable as exc:
            delay = GROUP_EVERY if exc.problem == "unreadable" else RETRY_AFTER
            self._group_retry[slug] = _now() + delay
            raise
        except Exception:
            self._group_retry[slug] = _now() + RETRY_AFTER
            raise
        else:
            self._group_retry.pop(slug, None)

    async def added(self, category_id: int) -> None:
        item = await self._find(category_id)
        if item is not None:
            now = _now()
            await self.timetable.plan(item.entry, now, covered=item.reaching_back(now))

    async def resumed(self, category_id: int) -> None:
        self._tries.pop(_key(category_id), None)
        item = await self._find(category_id)
        if item is not None:
            now = _now()
            # two, or a pause over a single run would lose deals
            least = item.reaching_back(now, periods=2)
            planned_before = now - 2 * item.period
            # before resume, which replaces next_run
            if await self.timetable.raise_covered(item.key, least, planned_before=planned_before):
                logger.info(
                    "%s: resumed, deals posted before %s are left out",
                    item.key, _local(least - _DAY),
                )
            await self.timetable.resume(item.entry, now)

    async def removed(self, category_id: int) -> None:
        key = _key(category_id)
        self._tries.pop(key, None)
        self._words.pop(key, None)
        self._refused.pop(key, None)
        await self.timetable.forget(key)

    async def preview(self, category_id: int) -> Preview | None:
        """What the group feed and the feed hold for the digest, sent or not; None: unreadable."""
        item = await self._find(category_id)
        if item is None:
            return None
        return await self._preview(item.slug, item.words, item.filters, item.reach)

    async def preview_flights(self) -> Preview:
        """Works without usable settings, too."""
        words = words_for(FLIGHT_SLUG, None)
        return await self._preview(FLIGHT_SLUG, words, Filters(0, None), _STALE_AFTER)

    async def _preview(
        self,
        slug: str,
        words: DigestWords | None,
        filters: Filters,
        reach: datetime.timedelta,
    ) -> Preview:
        group: list[Deal] = []
        note: str | None = None
        problem: str | None = None
        try:
            group = await self.source.group(slug)
        except SourceUnavailable as exc:
            problem = outage(exc)
            note = f"⚠️ {problem}."
            if exc.problem != "down":
                note = group_note(exc, feed=words is not None)
            group = await self.source.kept_group(slug, _now() - reach)
        except UnknownGroup:
            problem = "Pepper.pl has no such group"
            note = unknown_group_note(feed=words is not None)
            group = await self.source.kept_group(slug, _now() - reach)
        feed = await self._feed_deals(words, _now() - reach)
        return Preview(choose(group, feed, words, filters).deals, note, problem)

    async def _active(self) -> dict[str, Digest]:
        digests: dict[str, Digest] = {}
        for config in await self.db.get_active_categories():
            item = self._digest(config)
            if item is not None:
                digests[item.key] = item
        if self._flights is not None:
            digests[self._flights.key] = self._flights
        self._slugs = {item.slug for item in digests.values()}
        return digests

    async def _find(self, category_id: int) -> CategoryDigest | None:
        async with self.db.conn.execute(
            "SELECT * FROM category_configs WHERE id = ?", (category_id,)
        ) as cur:
            row = await cur.fetchone()
        return None if row is None else self._digest(dict(row))

    def _digest(self, config: dict[str, Any]) -> CategoryDigest | None:
        key = _key(config["id"])
        try:
            schedule = Schedule.parse(
                config["schedule_type"],
                config["schedule_time"],
                config["schedule_day"],
                config["schedule_date"],
            )
        except ValueError as e:
            if key not in self._broken:
                self._broken.add(key)
                logger.error("%s (%s) has an unusable schedule: %s", key, config["slug"], e)
            return None
        return CategoryDigest(
            key,
            config["slug"],
            config["channel_id"],
            schedule,
            self._words_of(key, config["slug"], config["words"]),
            Filters.stored(config),
            config,
        )

    def _words_of(self, key: str, slug: str, text: str | None) -> DigestWords | None:
        # digests are read every minute, and words_for logs an error for unreadable words
        known = self._words.get(key)
        if known is None or known[0] != text:
            known = self._words[key] = (text, words_for(slug, text))
        return known[1]

    def _pick(
        self,
        runs: list[Run],
        digests: dict[str, Digest],
        tries: dict[str, _Try],
        now: datetime.datetime,
    ) -> Run | None:
        ranked: list[tuple[tuple[bool, float, float], Run]] = []
        for run in runs:
            attempt = tries[run.name]
            if attempt.next_try is None:
                # what is only left to send need not wait for the group feed of another digest
                collects = attempt.collects(digests[run.name], now)
                rank = (False, float(collects), -run.planned.timestamp())
            elif attempt.next_try <= now:
                # the longest waiting one first, so retries cannot starve each other
                rank = (True, attempt.next_try.timestamp(), 0.0)
            else:
                continue
            ranked.append((rank, run))
        if not ranked:
            return None
        return min(ranked, key=lambda item: item[0])[1]

    async def _current_tries(
        self, runs: list[Run], digests: dict[str, Digest], now: datetime.datetime
    ) -> dict[str, _Try]:
        tries: dict[str, _Try] = {}
        for run in runs:
            item = digests[run.name]
            try:
                tries[run.name] = await self._current_try(run, item, now)
            except Exception as e:
                if run.name not in self._stuck:
                    self._stuck.add(run.name)
                    logger.error("%s (%s) skipped: %s", item.key, item.slug, e, exc_info=True)
            else:
                self._stuck.discard(run.name)
        return tries

    async def _current_try(self, run: Run, item: Digest, now: datetime.datetime) -> _Try:
        known = self._tries.get(run.name) or self._stored_try(run, item, now)
        if known is not None and known.planned == run.planned:
            self._tries[run.name] = known
            return known
        attempt = self._tries[run.name] = _Try(run.planned, feed_done=item.words is None)
        if run.first < run.planned:
            self._report_undone(run, item, known)
            # or a restart would report them again
            await self._save(run, item, attempt)
        return attempt

    def _stored_try(self, run: Run, item: Digest, now: datetime.datetime) -> _Try | None:
        if run.progress is None:
            return None
        try:
            stored = _Try.loads(run.progress)
        except ValueError as exc:
            logger.warning("%s (%s): unreadable progress ignored: %s", item.key, item.slug, exc)
            return None
        # the clock was set back or the value is damaged
        if stored.group_after is not None and stored.group_after > now + GROUP_SLOW_RETRY:
            stored.group_after = None
        return stored

    def _report_undone(self, run: Run, item: Digest, last: _Try | None) -> None:
        first = run.first
        if last is not None and first <= last.planned < run.planned:
            logger.warning(
                "%s (%s): run of %s was not done: %s",
                item.key, item.slug, _local(last.planned), last.reason or "interrupted",
            )
            first = next_run(run.schedule, last.planned)
        missed = runs_between(run.schedule, first, run.planned)
        if len(missed) > MISSED_LIMIT:
            logger.warning(
                "%s (%s): missed more than %d runs since %s, one late digest instead",
                item.key, item.slug, MISSED_LIMIT, _local(first),
            )
        elif missed:
            logger.warning(
                "%s (%s): missed %d run(s) from %s to %s, one late digest instead",
                item.key, item.slug, len(missed), _local(missed[0]), _local(missed[-1]),
            )

    async def _work(
        self, run: Run, item: Digest, attempt: _Try, now: datetime.datetime
    ) -> None:
        # before any await: a failure must not be retried at once
        attempt.next_try = now + RETRY_AFTER
        try:
            reason = await self._try_run(run, item, attempt, now)
        except Exception as e:
            logger.error("%s (%s) error: %s", item.key, item.slug, e, exc_info=True)
            reason = f"{type(e).__name__}: {e}"
        if reason is None:
            return
        if not attempt.group_done and attempt.group_after is not None:
            attempt.next_try = min(attempt.next_try, attempt.group_after)
        attempt.reason = reason
        await self._save(run, item, attempt)

    async def _try_run(
        self, run: Run, item: Digest, attempt: _Try, now: datetime.datetime
    ) -> str | None:
        """Why the run stays open; None when it is done, or its digest removed or paused."""
        if attempt.collects(item, now):
            if not await self._collect(run, item, attempt, now):
                return None
        if not await item.is_active(self.db):
            return None
        outcome = await self._flush(run, item, attempt)
        reasons = attempt.missing()
        if outcome.unknown_channel or outcome.waiting:
            reasons.append(f"{outcome.waiting} deals waiting: {outcome.reason}")
        # a note on an open group feed: it is blocked, unreadable or unknown
        elif (
            item.words is None
            and attempt.note
            and attempt.announce
            and not (attempt.sent or attempt.announced)
        ):
            failure = await self._announce(run, item, attempt, attempt.note)
            if failure is not None:
                reasons.append(f"announcement failed: {failure}")
        if reasons:
            return "; ".join(reasons)
        await self.timetable.done(run)
        logger.info(
            "%s: run of %s done, %d deals sent", item.key, _local(run.planned), attempt.sent
        )
        await item.finished(self.db)
        return None

    async def _collect(
        self, run: Run, item: Digest, attempt: _Try, now: datetime.datetime
    ) -> bool:
        """Offer the deals of the group feed and the feed; False when the digest is inactive."""
        words = None if item.words is None else item.words.text
        if attempt.words != words:
            attempt.feed_done = False
            attempt.words = words
        refusal: SourceUnavailable | UnknownGroup | None = None
        asked = attempt.asks_group(item, now)
        if asked:
            # set first: an unexpected error must not repeat the request either
            attempt.group_after = now + RETRY_AFTER
            try:
                await self._read_group(item.slug, ask_blocked=True)
            except (SourceUnavailable, UnknownGroup) as exc:
                refusal = exc

        start = item.feed_start(run.planned, run.covered)
        group = await self.source.kept_group(item.slug, start)
        feed = [] if attempt.feed_done else await self._feed_deals(item.words, start)
        feed_covers = (
            attempt.feed_done or item.words is None or await self._feed_covers(run.planned)
        )

        if not await item.is_active(self.db):
            return False
        choice = choose(group, feed, item.words, item.filters)
        await self.outbox.offer(item.recipient, choice.deals)
        if asked:
            self._judge_group(item, attempt, refusal, now)
        attempt.feed_done = feed_covers or (asked and refusal is None)
        attempt.reason = None
        await self._save(
            run, item, attempt,
            covered=feed_covers and attempt.group_done and attempt.note is None,
        )
        self._report_refused(item, run.planned, choice.refused)
        return True

    def _judge_group(
        self,
        item: Digest,
        attempt: _Try,
        refusal: SourceUnavailable | UnknownGroup | None,
        now: datetime.datetime,
    ) -> None:
        note: str | None = None
        attempt.group_done = refusal is None
        attempt.announce = False
        if isinstance(refusal, UnknownGroup):
            note = unknown_group_note(feed=item.words is not None)
            if note != attempt.note:
                logger.warning("digest group %s has no feed: %s", item.slug, refusal)
            attempt.announce = True
            attempt.group_after = now + GROUP_SLOW_RETRY
        elif refusal is not None:
            note = group_note(refusal, feed=item.words is not None)
            if note != attempt.note:
                level = logging.WARNING if refusal.problem == "down" else logging.ERROR
                logger.log(level, "Scrape failed for %s: %s", item.slug, refusal)
            attempt.announce = refusal.problem != "down"
            delay = GROUP_SLOW_RETRY if refusal.problem == "unreadable" else RETRY_AFTER
            attempt.group_after = now + delay
        attempt.note = note

    async def _feed_covers(self, planned: datetime.datetime) -> bool:
        last_read = (await self.source.status()).feed.last_read
        return last_read is not None and last_read >= planned - _FEED_SLACK

    async def _feed_deals(
        self, words: DigestWords | None, start: datetime.datetime
    ) -> list[Deal]:
        if words is None:
            return []
        return await self.source.kept_deals(_now() - start)

    def _report_refused(
        self, item: Digest, planned: datetime.datetime, refused: list[tuple[Deal, str]]
    ) -> None:
        latest, known = self._refused.get(item.key, (planned, set()))
        found = {(deal.thread_id, why) for deal, why in refused}
        for deal, why in refused:
            if (deal.thread_id, why) not in known:
                logger.info("deal %d not in %s: %s", deal.thread_id, item.key, why)
        self._refused[item.key] = (planned, known | found if latest == planned else found)

    async def _save(
        self, run: Run, item: Digest, attempt: _Try, *, covered: bool = False
    ) -> bool:
        try:
            await self.timetable.save_progress(run, attempt.dumps(), covered=covered)
        except Exception as exc:
            logger.warning("%s (%s): progress not saved: %s", item.key, item.slug, exc)
            return False
        return True

    async def _flush(self, run: Run, item: Digest, attempt: _Try) -> Flushed:
        limit = AgeLimit(
            posted_before=attempt.planned - item.stale_after,
            offered_before=attempt.planned,
        )
        outcome = await self.outbox.flush(
            item.recipient,
            lambda deals: item.embed(deals, attempt.note),
            limit=limit,
        )
        if outcome.sent > 0:
            # first of all: after a restart the run must know that it sent something
            attempt.sent += outcome.sent
            await self._save(run, item, attempt)
        if outcome.unknown_channel:
            await self._channel_missing(item, attempt)
        if outcome.sent > 0:
            logger.info("%s (%s): sent %d deals", item.key, item.slug, outcome.sent)
        return outcome

    async def _announce(self, run: Run, item: Digest, attempt: _Try, note: str) -> str | None:
        """Say why the digest is empty; returns why it was certainly not said."""
        attempt.announced = True
        if not await self._save(run, item, attempt):
            attempt.announced = False
            return "progress not saved"
        outcome = await self.outbox.announce(item.recipient, item.nothing(note))
        if outcome.uncertain:
            logger.warning(
                "%s (%s): the announcement may have arrived, it is not repeated",
                item.key, item.slug,
            )
        if outcome.reason is None or outcome.uncertain:
            return None
        attempt.announced = False
        await self._save(run, item, attempt)
        if outcome.unknown_channel:
            await self._channel_missing(item, attempt)
        return outcome.reason

    async def _channel_missing(self, item: Digest, attempt: _Try) -> None:
        if attempt.missing_channel != item.channel_id:
            attempt.missing_channel = item.channel_id
            logger.warning(item.channel_problem)
        await item.disable(self.db)
