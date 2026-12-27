from __future__ import annotations

import datetime
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import discord

from .category_manager import format_schedule, get_category_emoji
from .config import Config
from .deal import Deal
from .embeds import temperature_icon
from .phrases import rejection
from .pricing import price_label
from .source import SourceUnavailable
from .words import DigestWords

_TITLE_CUT = 80
_MERCHANT_CUT = 100
# Discord refuses a field value over 1024 characters, and one deal cannot be split
_LINK_LIMIT = 800


@dataclass(frozen=True)
class Filters:
    min_temperature: float
    max_price: float | None

    @classmethod
    def stored(cls, config: dict[str, Any]) -> Filters:
        return cls(config.get("min_temperature") or 0, config.get("max_price") or None)


@dataclass(frozen=True)
class Choice:
    deals: list[Deal]
    refused: list[tuple[Deal, str]]


def refusal(filters: Filters, deal: Deal) -> str | None:
    least = filters.min_temperature
    if least > 0:
        if deal.temperature is None:
            return f"temperature unknown, the digest wants at least {least:g}°"
        if deal.temperature < least:
            return f"temperature {deal.temperature:g}° is under the minimum of {least:g}°"
    return rejection(filters.max_price, deal.price, deal.title, owner="the digest")


def _rank(deal: Deal) -> tuple[bool, float, float]:
    return deal.temperature is None, -(deal.temperature or 0.0), -deal.posted_at.timestamp()


def choose(
    page: Sequence[Deal], feed: Sequence[Deal], words: DigestWords | None, filters: Filters
) -> Choice:
    candidates: dict[int, Deal] = {}
    if words is not None:
        candidates.update((deal.thread_id, deal) for deal in feed if words.matches(deal))
    # the page knows more: temperature and whether the deal has expired
    candidates.update((deal.thread_id, deal) for deal in page)
    choice = Choice([], [])
    for deal in sorted(candidates.values(), key=_rank):
        why = "expired" if deal.expired else refusal(filters, deal)
        if why is None:
            choice.deals.append(deal)
        else:
            choice.refused.append((deal, why))
    return choice


def outage(exc: SourceUnavailable) -> str:
    state = "down" if exc.problem == "down" else "blocked"
    since = exc.since.astimezone(Config.TIMEZONE).strftime("%Y-%m-%d %H:%M")
    return f"Group pages {state} since {since}"


def page_note(exc: SourceUnavailable, *, feed: bool = True) -> str:
    if exc.problem == "down":
        rest = "their deals follow when they answer."
    elif not feed:
        rest = "new deals of this group cannot be read."
    else:
        rest = "new deals come from the news feed, without temperature."
    return f"⚠️ {outage(exc)}: {rest}"


def noted_outage(note: str) -> str:
    """The outage() inside a page_note()."""
    return note.removeprefix("⚠️ ").partition(": ")[0]


def _title(category: dict[str, Any]) -> str:
    slug = category["slug"]
    return f"{get_category_emoji(slug)} {category.get('name') or slug}"


def _any_temperature(deals: list[Deal]) -> bool:
    return any(deal.temperature is not None for deal in deals)


def _summary(deals: list[Deal]) -> str:
    text = f"Found **{len(deals)}** new {'deal' if len(deals) == 1 else 'deals'}."
    if _any_temperature(deals):
        text += " Hottest:"
    return text


def _short_link(deal: Deal) -> str:
    if len(deal.link) <= _LINK_LIMIT:
        return deal.link
    return f"{Config.BASE_URL}/share-deal/{deal.thread_id}"


def _add_deal(embed: discord.Embed, number: int, deal: Deal, *, shop: str, view: str) -> None:
    title = deal.title
    if len(title) > _TITLE_CUT:
        title = title[:_TITLE_CUT] + "…"
    parts = [f"💰 **{price_label(deal.price)}**"]
    if deal.temperature is not None:
        temp = int(deal.temperature)
        parts.append(f"{temperature_icon(temp)} {temp}°")
    if deal.merchant:
        parts.append(f"{shop} {deal.merchant[:_MERCHANT_CUT]}")
    embed.add_field(
        name=f"{number}. {title}",
        value=f"{' | '.join(parts)}\n[🔗 {view}]({_short_link(deal)})",
        inline=False,
    )


def _embed(
    title: str, summary: str, deals: list[Deal], note: str | None, *, shop: str, view: str
) -> discord.Embed:
    description = summary if note is None else f"{summary}\n{note}"
    embed = discord.Embed(title=title, description=description, color=Config.COLOR_PRIMARY)
    for number, deal in enumerate(deals, 1):
        _add_deal(embed, number, deal, shop=shop, view=view)
    picture = next((deal.picture for deal in deals if deal.picture), None)
    if picture:
        embed.set_thumbnail(url=picture)
    return embed


def digest_embed(
    category: dict[str, Any], deals: list[Deal], note: str | None = None
) -> discord.Embed:
    embed = _embed(_title(category), _summary(deals), deals, note, shop="🪐", view="View deal")
    return embed.set_footer(text=f"Pepper.pl • {format_schedule(category)}")


def flight_embed(deals: list[Deal], note: str | None, hour: int | None) -> discord.Embed:
    today = datetime.datetime.now(Config.TIMEZONE).date()
    summary = f"Znaleziono **{len(deals)}** okazji."
    if _any_temperature(deals):
        summary += " Najlepsze:"
    footer = "Pepper.pl Bot"
    if hour is not None:
        footer += f" • Aktualizacja codzienna o {hour:02d}:00"
    embed = _embed(
        f"✈️ Dzienny Raport Lotniczy - {today}", summary, deals, note,
        shop="🏪", view="Zobacz okazję",
    )
    return embed.set_footer(text=footer)


def nothing_embed(category: dict[str, Any], note: str) -> discord.Embed:
    """For a digest without words whose page_note() says why it is empty."""
    return discord.Embed(
        title=_title(category),
        description=(
            f"⚠️ {noted_outage(note)}: this digest reads only the group page, so it has "
            "nothing to show. Give it words to fill it from the news feed: "
            f"`p cat words:{category['slug']} a, b`."
        ),
        color=Config.COLOR_PRIMARY,
    )
