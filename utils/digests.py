from __future__ import annotations

import datetime
import json
import logging
from dataclasses import dataclass
from typing import Any

from .config import Config
from .db import Database
from .deal import Deal
from .digest_content import (
    Filters,
    choose,
    digest_embed,
    noted_outage,
    nothing_embed,
    outage,
    page_note,
)
from .outbox import AgeLimit, Flushed, Outbox, Recipient, digest
from .source import PepperSource, SourceUnavailable, UnknownGroup
from .timetable import (
    MISSED_LIMIT,
    Entry,
    Kind,
    Run,
    Schedule,
    Timetable,
    next_run,
    runs_between,
)
from .words import DigestWords, words_for

logger = logging.getLogger("PepperBot.Digests")

RETRY_AFTER = datetime.timedelta(minutes=15)
_FEED_SLACK = datetime.timedelta(minutes=20)
_STALE_AFTER = datetime.timedelta(days=7)
_DAY = datetime.timedelta(days=1)
_PERIODS: dict[Kind, datetime.timedelta] = {
    "daily": datetime.timedelta(days=1),
    "weekly": datetime.timedelta(days=7),
    "biweekly": datetime.timedelta(days=14),
    "monthly": datetime.timedelta(days=31),
}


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
class Digest:
    key: str
    slug: str
    channel_id: int
    schedule: Schedule
    config: dict[str, Any]
    words: DigestWords | None
    filters: Filters

    @property
    def category_id(self) -> int:
        return int(self.config["id"])

    @property
    def recipient(self) -> Recipient:
        return digest(self.key, self.channel_id)

    @property
    def entry(self) -> Entry:
        return Entry(self.key, self.schedule, _utc(self.config.get("last_run")))

    @property
    def period(self) -> datetime.timedelta:
        return _PERIODS[self.schedule.kind]

    @property
    def reach(self) -> datetime.timedelta:
        """How far back a run looks when nothing better is known."""
        return max(_STALE_AFTER, self.period + _DAY)

    def feed_start(
        self, planned: datetime.datetime, covered: datetime.datetime | None
    ) -> datetime.datetime:
        if covered is not None:
            return covered - _DAY
        start = planned - self.reach
        created = _utc(self.config.get("created_at"))
        return start if created is None else max(start, created - self.period)

    def reaching_back(self, now: datetime.datetime, periods: int = 1) -> datetime.datetime:
        """The covered time that lets the next run reach back so many periods from now."""
        return now - periods * self.period + _DAY


@dataclass(frozen=True)
class Preview:
    deals: list[Deal]
    note: str | None = None
    problem: str | None = None  # why there is no group page


@dataclass
class _Try:
    planned: datetime.datetime
    page_done: bool = False
    page_after: datetime.datetime | None = None
    feed_done: bool = False
    note: str | None = None
    sent: int = 0
    announced: bool = False
    reason: str | None = None
    next_try: datetime.datetime | None = None  # not stored: a restart may send at once

    @classmethod
    def loads(cls, text: str) -> _Try:
        try:
            data = json.loads(text)
            page_after = data["page_after"]
            return cls(
                planned=_moment(data["planned"]),
                page_done=bool(data["page_done"]),
                page_after=None if page_after is None else _moment(page_after),
                feed_done=bool(data["feed_done"]),
                note=None if data["note"] is None else str(data["note"]),
                sent=int(data["sent"]),
                announced=bool(data.get("announced")),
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
                "page_done": self.page_done,
                "page_after": None if self.page_after is None else self.page_after.timestamp(),
                "feed_done": self.feed_done,
                "note": self.note,
                "sent": self.sent,
                "announced": self.announced,
                "reason": self.reason,
            }
        )

    def asks_page(self, item: Digest, now: datetime.datetime) -> bool:
        # an open run without words has nothing but the page, which may be back
        wanted = not self.page_done or (item.words is None and self.note is not None)
        return wanted and (self.page_after is None or self.page_after <= now)

    def missing(self) -> list[str]:
        """What the run has not read yet, for the log."""
        parts: list[str] = []
        if not self.page_done:
            parts.append("page not read" if self.note is None else _page_reason(self.note))
        if not self.feed_done:
            parts.append(f"feed not read since {_local(self.planned - _FEED_SLACK)}")
        return parts


def _page_reason(note: str) -> str:
    text = noted_outage(note)
    state = "down" if " down since " in text else "blocked"
    return f"page {state}: {text[0].lower()}{text[1:]}"


class Digests:
    def __init__(self, db: Database, source: PepperSource, outbox: Outbox) -> None:
        self.db = db
        self.source = source
        self.outbox = outbox
        self.timetable = Timetable(db)
        self._tries: dict[str, _Try] = {}
        self._broken: set[str] = set()
        self._stuck: set[str] = set()
        self._words: dict[str, tuple[str | None, DigestWords | None]] = {}
        # what the latest run of each digest refused: (thread id, reason)
        self._refused: dict[str, tuple[datetime.datetime, set[tuple[int, str]]]] = {}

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
            picked = self._pick(runs, tries, now)
            if picked is None:
                return
            await self._work(picked, digests[picked.name], tries[picked.name], now)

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
            await self.timetable.resume(item.entry, now)
            # two, or a pause over a single run would lose deals
            least = item.reaching_back(now, periods=2)
            if await self.timetable.raise_covered(item.key, least):
                logger.info(
                    "%s: resumed, deals posted before %s are left out",
                    item.key, _local(least - _DAY),
                )

    async def words_given(self, category_id: int) -> None:
        """Call it before the new words are stored, or a run could use them too early."""
        item = await self._find(category_id)
        if item is not None and item.words is None:
            await self.timetable.set_covered(item.key, item.reaching_back(_now()))

    async def removed(self, category_id: int) -> None:
        key = _key(category_id)
        self._tries.pop(key, None)
        self._words.pop(key, None)
        self._refused.pop(key, None)
        await self.timetable.forget(key)

    async def preview(self, category_id: int) -> Preview | None:
        """What the page and the feed hold for the digest, sent or not; None: unreadable."""
        item = await self._find(category_id)
        if item is None:
            return None
        page: list[Deal] = []
        note: str | None = None
        problem: str | None = None
        try:
            page = await self.source.group(item.slug)
        except SourceUnavailable as exc:
            problem = outage(exc)
            note = f"⚠️ {problem}."
            if exc.problem != "down":
                note = page_note(exc, feed=item.words is not None)
        except UnknownGroup:
            problem = "Pepper.pl has no such group"
        feed = await self._feed_deals(item, _now() - item.reach)
        return Preview(choose(page, feed, item.words, item.filters).deals, note, problem)

    async def _active(self) -> dict[str, Digest]:
        digests: dict[str, Digest] = {}
        for config in await self.db.get_active_categories():
            item = self._digest(config)
            if item is not None:
                digests[item.key] = item
        return digests

    async def _find(self, category_id: int) -> Digest | None:
        async with self.db.conn.execute(
            "SELECT * FROM category_configs WHERE id = ?", (category_id,)
        ) as cur:
            row = await cur.fetchone()
        return None if row is None else self._digest(dict(row))

    async def _is_active(self, item: Digest) -> bool:
        async with self.db.conn.execute(
            "SELECT 1 FROM category_configs WHERE id = ? AND status = 'active'",
            (item.category_id,),
        ) as cur:
            return await cur.fetchone() is not None

    def _digest(self, config: dict[str, Any]) -> Digest | None:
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
        return Digest(
            key,
            config["slug"],
            config["channel_id"],
            schedule,
            config,
            self._words_of(key, config["slug"], config["words"]),
            Filters.stored(config),
        )

    def _words_of(self, key: str, slug: str, text: str | None) -> DigestWords | None:
        # digests are read every minute, and words_for logs an error for unreadable words
        known = self._words.get(key)
        if known is None or known[0] != text:
            known = self._words[key] = (text, words_for(slug, text))
        return known[1]

    def _pick(
        self, runs: list[Run], tries: dict[str, _Try], now: datetime.datetime
    ) -> Run | None:
        ranked: list[tuple[bool, float, Run]] = []
        for run in runs:
            next_try = tries[run.name].next_try
            if next_try is None or next_try <= now:
                ranked.append((next_try is not None, -run.planned.timestamp(), run))
        if not ranked:
            return None
        return min(ranked, key=lambda item: item[:2])[2]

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
        if stored.page_after is not None and stored.page_after > now + RETRY_AFTER:
            stored.page_after = None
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
            logger.error("Category %s error: %s", item.slug, e, exc_info=True)
            await self._count(item, errors=1)
            reason = f"{type(e).__name__}: {e}"
        if reason is None:
            return
        if not attempt.page_done and attempt.page_after is not None:
            attempt.next_try = min(attempt.next_try, attempt.page_after)
        attempt.reason = reason
        await self._save(run, item, attempt)

    async def _try_run(
        self, run: Run, item: Digest, attempt: _Try, now: datetime.datetime
    ) -> str | None:
        """Why the run stays open; None when it is done, or its digest removed or paused."""
        if not (attempt.page_done and attempt.feed_done) or attempt.asks_page(item, now):
            if not await self._collect(run, item, attempt, now):
                return None
        if not await self._is_active(item):
            return None
        outcome = await self._flush(run, item, attempt)
        reasons = attempt.missing()
        if outcome.unknown_channel or outcome.waiting:
            reasons.append(f"{outcome.waiting} deals waiting: {outcome.reason}")
        # a note on a page that is done: it is blocked or unreadable
        elif (
            item.words is None
            and attempt.note
            and not (reasons or attempt.sent or attempt.announced)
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
        await self.db.update_category_last_run(item.category_id)
        return None

    async def _collect(
        self, run: Run, item: Digest, attempt: _Try, now: datetime.datetime
    ) -> bool:
        """Offer the deals of the page and the feed; False when the digest is not active."""
        page: list[Deal] = []
        refusal: SourceUnavailable | UnknownGroup | None = None
        asked = attempt.asks_page(item, now)
        if asked:
            # set first: an unexpected error must not repeat the request either
            attempt.page_after = now + RETRY_AFTER
            try:
                page = await self.source.group(item.slug, for_digest=True)
            except (SourceUnavailable, UnknownGroup) as exc:
                refusal = exc

        feed: list[Deal] = []
        covered = attempt.feed_done or item.words is None or await self._feed_covers(run.planned)
        offers_feed = item.words is not None and not attempt.feed_done
        if offers_feed:
            feed = await self._feed_deals(item, item.feed_start(run.planned, run.covered))

        if not await self._is_active(item):
            return False
        choice = choose(page, feed, item.words, item.filters)
        found = await self.outbox.offer(
            item.recipient, choice.deals, listed={deal.thread_id for deal in page}
        )
        await self.outbox.dismiss(
            item.recipient, [deal for deal in page if deal.expired], "expired on Pepper"
        )
        if asked:
            self._judge_page(item, attempt, refusal, covered)
        attempt.feed_done = covered or (asked and refusal is None)
        attempt.reason = None
        await self._save(run, item, attempt, covered=offers_feed and covered)
        self._report_refused(item, run.planned, choice.refused)
        await self._count(item, found=found, errors=0 if refusal is None else 1)
        return True

    def _judge_page(
        self,
        item: Digest,
        attempt: _Try,
        refusal: SourceUnavailable | UnknownGroup | None,
        covered: bool,
    ) -> None:
        attempt.page_done = True
        note: str | None = None
        if isinstance(refusal, UnknownGroup):
            logger.warning("digest group %s has no page: %s", item.slug, refusal)
        elif refusal is not None:
            note = page_note(refusal, feed=item.words is not None)
            down = refusal.problem == "down"
            # with nothing from the feed yet, a blocked page may be back before it
            attempt.page_done = not down and (covered or refusal.problem != "blocked")
            if note != attempt.note:
                level = logging.WARNING if down else logging.ERROR
                logger.log(level, "Scrape failed for %s: %s", item.slug, refusal)
        attempt.note = note

    async def _feed_covers(self, planned: datetime.datetime) -> bool:
        last_read = (await self.source.status()).feed.last_read
        return last_read is not None and last_read >= planned - _FEED_SLACK

    async def _feed_deals(self, item: Digest, start: datetime.datetime) -> list[Deal]:
        if item.words is None:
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

    async def _count(
        self, item: Digest, *, found: int = 0, sent: int = 0, errors: int = 0
    ) -> None:
        try:
            await self.db.update_category_stats(item.category_id, found, sent, errors=errors)
        except Exception as exc:
            logger.warning("%s (%s): statistics not saved: %s", item.key, item.slug, exc)

    async def _flush(self, run: Run, item: Digest, attempt: _Try) -> Flushed:
        limit = AgeLimit(
            posted_before=attempt.planned - _STALE_AFTER,
            offered_before=attempt.planned,
            hold=not attempt.page_done,
        )
        outcome = await self.outbox.flush(
            item.recipient,
            lambda deals: digest_embed(item.config, deals, attempt.note),
            limit=limit,
        )
        if outcome.sent > 0:
            # first of all: after a restart the run must know that it sent something
            attempt.sent += outcome.sent
            await self._save(run, item, attempt)
        if outcome.unknown_channel:
            await self._disable(item)
        if outcome.sent > 0:
            logger.info("Sent %d deals for category %s", outcome.sent, item.slug)
            await self._count(item, sent=outcome.sent)
        return outcome

    async def _announce(self, run: Run, item: Digest, attempt: _Try, note: str) -> str | None:
        """Say why the digest is empty; returns why it was certainly not said."""
        attempt.announced = True
        if not await self._save(run, item, attempt):
            attempt.announced = False
            return "progress not saved"
        outcome = await self.outbox.announce(item.recipient, nothing_embed(item.config, note))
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
            await self._disable(item)
        return outcome.reason

    async def _disable(self, item: Digest) -> None:
        logger.warning("Channel %d missing for %s", item.channel_id, item.slug)
        await self.db.update_category_status(item.config["guild_id"], item.slug, "disabled")
