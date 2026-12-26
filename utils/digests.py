from __future__ import annotations

import datetime
import json
import logging
from dataclasses import dataclass
from typing import Any

import discord

from . import category_manager as catmgr
from .config import Config
from .db import Database
from .deal import Deal
from .embeds import temperature_icon
from .outbox import Flushed, Outbox, Recipient, digest
from .pricing import price_text
from .source import PepperSource, SourceUnavailable, UnknownGroup
from .timetable import (
    MISSED_LIMIT,
    Entry,
    Run,
    Schedule,
    Timetable,
    next_run,
    runs_between,
)

logger = logging.getLogger("PepperBot.Digests")

RETRY_AFTER = datetime.timedelta(minutes=15)


def digest_deals(category: dict[str, Any], deals: list[Deal]) -> list[Deal]:
    min_temperature = category.get("min_temperature") or 0
    max_price = category.get("max_price")
    kept: list[Deal] = []
    for deal in deals:
        if min_temperature > 0 and (
            deal.temperature is None or deal.temperature < min_temperature
        ):
            continue
        if max_price and deal.price and deal.price > max_price:
            continue
        kept.append(deal)
    kept.sort(key=lambda deal: (deal.temperature is None, -(deal.temperature or 0.0)))
    return kept


def digest_embed(category: dict[str, Any], deals: list[Deal]) -> discord.Embed:
    emoji = catmgr.get_category_emoji(category["slug"])
    embed = discord.Embed(
        title=f"{emoji} {category.get('name') or category['slug']}",
        description=f"Found **{len(deals)}** new deals. Hottest:",
        color=Config.COLOR_PRIMARY,
    )
    for i, deal in enumerate(deals, 1):
        price = price_text(deal.price) or "???"
        merchant = deal.merchant or "Nieznany"
        head = f"💰 **{price}**"
        if deal.temperature is not None:
            temp = int(deal.temperature)
            head += f" | {temperature_icon(temp)} {temp}°"
        embed.add_field(
            name=f"{i}. {deal.title[:80]}...",
            value=f"{head} | 🪐 {merchant}\n[🔗 View deal]({deal.link})",
            inline=False,
        )
    embed.set_footer(text=f"Pepper.pl • {catmgr.format_schedule(category)}")
    picture = next((deal.picture for deal in deals if deal.picture), None)
    if picture:
        embed.set_thumbnail(url=picture)
    return embed


def _key(category_id: int) -> str:
    return f"category:{category_id}"


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def _moment(stamp: float) -> datetime.datetime:
    return datetime.datetime.fromtimestamp(stamp, tz=datetime.timezone.utc)


def _local(moment: datetime.datetime) -> str:
    return moment.astimezone(Config.TIMEZONE).strftime("%Y-%m-%d %H:%M")


def _last_run(text: str | None) -> datetime.datetime | None:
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

    @property
    def category_id(self) -> int:
        return int(self.config["id"])

    @property
    def recipient(self) -> Recipient:
        return digest(self.key, self.channel_id)

    @property
    def entry(self) -> Entry:
        return Entry(self.key, self.schedule, _last_run(self.config["last_run"]))


@dataclass
class _Try:
    planned: datetime.datetime
    next_try: datetime.datetime | None = None
    page_pending: bool = True
    sent: int = 0
    reason: str | None = None

    @classmethod
    def loads(cls, text: str) -> _Try:
        try:
            data = json.loads(text)
            next_try = data["next_try"]
            return cls(
                planned=_moment(data["planned"]),
                next_try=None if next_try is None else _moment(next_try),
                page_pending=bool(data["page_pending"]),
                sent=int(data["sent"]),
                reason=data["reason"],
            )
        except (
            KeyError, TypeError, ValueError, OverflowError, OSError, RecursionError,
        ) as exc:
            raise ValueError(f"{type(exc).__name__}: {exc}") from exc

    def dumps(self) -> str:
        # once the page is read, a restart may send at once
        wait = self.next_try if self.page_pending else None
        return json.dumps(
            {
                "planned": self.planned.timestamp(),
                "next_try": None if wait is None else wait.timestamp(),
                "page_pending": self.page_pending,
                "sent": self.sent,
                "reason": self.reason,
            }
        )


class Digests:
    def __init__(self, db: Database, source: PepperSource, outbox: Outbox) -> None:
        self.db = db
        self.source = source
        self.outbox = outbox
        self.timetable = Timetable(db)
        self._tries: dict[str, _Try] = {}
        self._broken: set[str] = set()
        self._stuck: set[str] = set()

    async def start(self) -> None:
        digests = await self._active()
        # plans the missing rows before anything is sent
        await self.timetable.due([item.entry for item in digests.values()], _now())
        for item in digests.values():
            try:
                if await self._is_active(item):
                    await self._flush(item)
            except Exception as e:
                logger.error("Category %s error: %s", item.slug, e, exc_info=True)

    async def run_due(self) -> None:
        while True:
            # asked again each time, so a later digest does not wait behind a queue
            digests = await self._active()
            now = _now()
            runs = await self.timetable.due([item.entry for item in digests.values()], now)
            tries = await self._current_tries(runs, digests, now)
            runs = [run for run in runs if run.name in tries]
            picked = self._pick(runs, tries, digests, now)
            if picked is None:
                return
            await self._work(picked, digests[picked.name], tries[picked.name], now)

    async def added(self, category_id: int) -> None:
        item = await self._find(category_id)
        if item is not None:
            await self.timetable.plan(item.entry, _now())

    async def resumed(self, category_id: int) -> None:
        self._tries.pop(_key(category_id), None)
        item = await self._find(category_id)
        if item is not None:
            await self.timetable.resume(item.entry, _now())

    async def removed(self, category_id: int) -> None:
        self._tries.pop(_key(category_id), None)
        await self.timetable.forget(_key(category_id))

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
        return Digest(key, config["slug"], config["channel_id"], schedule, config)

    def _pick(
        self,
        runs: list[Run],
        tries: dict[str, _Try],
        digests: dict[str, Digest],
        now: datetime.datetime,
    ) -> Run | None:
        ranked: list[tuple[bool, float, int, Run]] = []
        for run in runs:
            next_try = tries[run.name].next_try
            if next_try is not None and now < next_try:
                continue
            category_id = digests[run.name].category_id
            ranked.append((next_try is not None, -run.planned.timestamp(), category_id, run))
        if not ranked:
            return None
        return min(ranked, key=lambda item: item[:3])[3]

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
        attempt = self._tries[run.name] = _Try(run.planned)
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
        if stored.next_try is not None and stored.next_try > now + RETRY_AFTER:
            stored.next_try = None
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
            reason = await self._try_run(run, item, attempt)
        except Exception as e:
            logger.error("Category %s error: %s", item.slug, e, exc_info=True)
            await self._count(item, errors=1)
            reason = f"{type(e).__name__}: {e}"
        if reason is not None and (attempt.page_pending or reason != attempt.reason):
            attempt.reason = reason
            await self._save(run, item, attempt)

    async def _try_run(self, run: Run, item: Digest, attempt: _Try) -> str | None:
        """Why the run stays open; None when it is done, or its digest removed or paused."""
        reasons: list[str] = []
        if attempt.page_pending:
            deals: list[Deal] = []
            refusal: SourceUnavailable | UnknownGroup | None = None
            try:
                deals = await self.source.group(item.slug, for_digest=True)
            except (SourceUnavailable, UnknownGroup) as exc:
                refusal = exc
            if not await self._is_active(item):
                return None
            if isinstance(refusal, SourceUnavailable) and refusal.problem == "down":
                logger.warning("Scrape failed for %s: %s", item.slug, refusal)
                reasons.append(f"page down: {refusal}")
            else:
                if isinstance(refusal, SourceUnavailable):
                    logger.error("Scrape failed for %s: %s", item.slug, refusal)
                elif refusal is not None:
                    logger.warning("digest group %s has no page: %s", item.slug, refusal)
                deals = [deal for deal in deals if not deal.expired]
                await self.outbox.offer(item.recipient, digest_deals(item.config, deals))
                attempt.page_pending = False
                attempt.reason = None
                await self._save(run, item, attempt)
            await self._count(item, found=len(deals), errors=0 if refusal is None else 1)
        if not await self._is_active(item):
            return None
        outcome = await self._flush(item)
        attempt.sent += outcome.sent
        if outcome.unknown_channel or outcome.waiting:
            reasons.append(f"{outcome.waiting} deals waiting: {outcome.reason}")
        if reasons:
            return "; ".join(reasons)
        await self.timetable.done(run)
        logger.info(
            "%s: run of %s done, %d deals sent", item.key, _local(run.planned), attempt.sent
        )
        await self.db.update_category_last_run(item.category_id)
        return None

    async def _save(self, run: Run, item: Digest, attempt: _Try) -> None:
        try:
            await self.timetable.save_progress(run, attempt.dumps())
        except Exception as exc:
            logger.warning("%s (%s): progress not saved: %s", item.key, item.slug, exc)

    async def _count(
        self, item: Digest, *, found: int = 0, sent: int = 0, errors: int = 0
    ) -> None:
        try:
            await self.db.update_category_stats(item.category_id, found, sent, errors=errors)
        except Exception as exc:
            logger.warning("%s (%s): statistics not saved: %s", item.key, item.slug, exc)

    async def _flush(self, item: Digest) -> Flushed:
        outcome = await self.outbox.flush(
            item.recipient, lambda deals: digest_embed(item.config, deals)
        )
        if outcome.unknown_channel:
            logger.warning("Channel %d missing for %s", item.channel_id, item.slug)
            await self.db.update_category_status(
                item.config["guild_id"], item.slug, "disabled"
            )
        if outcome.sent > 0:
            logger.info("Sent %d deals for category %s", outcome.sent, item.slug)
            await self._count(item, sent=outcome.sent)
        return outcome
