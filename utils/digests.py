from __future__ import annotations

import datetime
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
from .timetable import Entry, Run, Schedule, Timetable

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
    next_try: datetime.datetime
    page_pending: bool = True
    sent: int = 0


class Digests:
    def __init__(self, db: Database, source: PepperSource, outbox: Outbox) -> None:
        self.db = db
        self.source = source
        self.outbox = outbox
        self.timetable = Timetable(db)
        self._tries: dict[str, _Try] = {}
        self._broken: set[str] = set()

    async def start(self) -> None:
        digests = await self._active()
        # plans the missing rows before anything is sent
        await self.timetable.due([item.entry for item in digests.values()], _now())
        for item in digests.values():
            try:
                await self._flush(item)
            except Exception as e:
                logger.error("Category %s error: %s", item.slug, e, exc_info=True)

    async def run_due(self) -> None:
        while True:
            # asked again each time, so a later digest does not wait behind a queue
            digests = await self._active()
            now = _now()
            runs = await self.timetable.due([item.entry for item in digests.values()], now)
            run = self._pick(runs, digests, now)
            if run is None:
                return
            await self._work(run, digests[run.name], now)

    async def added(self, category_id: int) -> None:
        item = await self._find(category_id)
        if item is not None:
            await self.timetable.plan(item.entry, _now())

    async def resumed(self, category_id: int) -> None:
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
        self, runs: list[Run], digests: dict[str, Digest], now: datetime.datetime
    ) -> Run | None:
        ranked: list[tuple[bool, float, int, Run]] = []
        for run in runs:
            attempt = self._tries.get(run.name)
            tried = attempt is not None and attempt.planned == run.planned
            if attempt is not None and tried and now < attempt.next_try:
                continue
            category_id = digests[run.name].category_id
            ranked.append((tried, -run.planned.timestamp(), category_id, run))
        if not ranked:
            return None
        return min(ranked, key=lambda item: item[:3])[3]

    async def _work(self, run: Run, item: Digest, now: datetime.datetime) -> None:
        attempt = self._tries.get(run.name)
        if attempt is None or attempt.planned != run.planned:
            attempt = self._tries[run.name] = _Try(run.planned, now + RETRY_AFTER)
        # before any await: a failure must not be retried at once
        attempt.next_try = now + RETRY_AFTER
        try:
            if attempt.page_pending:
                await self._read_page(item, attempt)
            outcome = await self._flush(item)
            attempt.sent += outcome.sent
            if outcome.unknown_channel or outcome.waiting or attempt.page_pending:
                return
            await self.timetable.done(run)
            await self.db.update_category_last_run(item.category_id)
            logger.info(
                "%s: run of %s done, %d deals sent",
                item.key,
                run.planned.astimezone(Config.TIMEZONE).strftime("%Y-%m-%d %H:%M"),
                attempt.sent,
            )
        except Exception as e:
            logger.error("Category %s error: %s", item.slug, e, exc_info=True)
            await self.db.update_category_stats(item.category_id, 0, 0, errors=1)

    async def _read_page(self, item: Digest, attempt: _Try) -> None:
        try:
            deals = await self.source.group(item.slug, for_digest=True)
        except SourceUnavailable as exc:
            if exc.problem == "down":
                logger.warning("Scrape failed for %s: %s", item.slug, exc)
            else:
                logger.error("Scrape failed for %s: %s", item.slug, exc)
                attempt.page_pending = False
            await self.db.update_category_stats(item.category_id, 0, 0, errors=1)
        except UnknownGroup as exc:
            logger.warning("digest group %s has no page: %s", item.slug, exc)
            attempt.page_pending = False
            await self.db.update_category_stats(item.category_id, 0, 0, errors=1)
        else:
            live = [deal for deal in deals if not deal.expired]
            await self.outbox.offer(item.recipient, digest_deals(item.config, live))
            attempt.page_pending = False
            await self.db.update_category_stats(item.category_id, len(live), 0)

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
            await self.db.update_category_stats(item.category_id, 0, outcome.sent)
        return outcome
