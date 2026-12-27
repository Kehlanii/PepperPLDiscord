import logging
import re
from typing import Any

import discord

from .source import PepperSource, UnknownGroup
from .timetable import WEEKDAYS
from .words import STARTING_WORDS, words_for

logger = logging.getLogger("PepperBot.CategoryManager")

_EMOJI_MAP = {
    "bilety-lotnicze": "✈️",
    "podzespoly-komputerowe": "💻",
    "smartfony": "📱",
    "gry": "🎮",
    "lego": "🧱",
    "laptopy": "💻",
    "dom-i-ogrod": "🏡",
    "narzedzia": "🔧",
    "elektronika": "⚡",
    "konsole": "🎮",
    "moda-i-akcesoria": "👔",
    "zabawki": "🧸",
    "sport-i-wypoczynek": "⚽",
    "ksiazki": "📚",
    "zdrowie-i-uroda": "💄",
    "jedzenie-i-napoje": "🍕",
    "dom-i-meble": "🛋️",
    "tv-audio-foto": "📺",
    "auto-moto": "🚗",
}

_VALID_FREQUENCIES = ("daily", "weekly", "biweekly", "monthly")
_TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
_SLUG_RE = re.compile(r"^[a-z0-9-]+$")


def get_category_emoji(slug: str) -> str:
    return _EMOJI_MAP.get(slug, "📂")


def format_schedule(cat: dict[str, Any]) -> str:
    # Handles both DB rows (schedule_type) and temp dicts (type)
    stype = cat.get("schedule_type") or cat.get("type", "")
    time = cat.get("schedule_time") or cat.get("time", "??:??")
    day = cat.get("schedule_day") or cat.get("day")
    date = cat.get("schedule_date") or cat.get("date")

    if stype == "daily":
        return f"Daily at {time}"
    if stype == "weekly":
        return f"Weekly ({(day or '?').capitalize()}) at {time}"
    if stype == "biweekly":
        return f"Biweekly ({(day or '?').capitalize()}) at {time}"
    if stype == "monthly":
        return f"Monthly (day {date or '?'}) at {time}"
    return "Unknown schedule"


def words_text(slug: str, stored: str | None) -> str:
    words = words_for(slug, stored)
    if words is None:
        return "none: group page only"
    if words is STARTING_WORDS.get(slug):
        return f"starting list: {words.text}"
    return words.text


async def validate_slug(source: PepperSource, slug: str) -> str | None:
    """The refusal, or None when the slug exists. Raises SourceUnavailable when unreadable."""
    if not _SLUG_RE.match(slug) or len(slug) > 50:
        return "Invalid slug. Lowercase letters, numbers, hyphens only (max 50)."
    try:
        deals = await source.group(slug, for_digest=True)
    except UnknownGroup:
        deals = []
    if deals:
        return None
    return f"Category '{slug}' not found on Pepper.pl"


async def validate_channel(
    bot: discord.Client, channel: discord.TextChannel,
) -> str | None:
    perms = channel.permissions_for(channel.guild.me)
    if not perms.send_messages:
        return f"Missing 'Send Messages' in {channel.mention}"
    if not perms.embed_links:
        return f"Missing 'Embed Links' in {channel.mention}"
    return None


def parse_schedule(
    frequency: str, time: str, day: str | None = None, date: int | None = None,
) -> dict[str, Any] | str:
    if not _TIME_RE.match(time):
        return "Time must be HH:MM format (e.g., 09:00)"

    freq = frequency.lower()
    if freq not in _VALID_FREQUENCIES:
        return f"Frequency must be one of: {', '.join(_VALID_FREQUENCIES)}"

    if freq in ("weekly", "biweekly") and not day:
        return f"{freq} requires a day (e.g., monday)"

    if freq == "monthly":
        if not date:
            return "Monthly requires a date (1-31)"
        if not 1 <= date <= 31:
            return "Date must be 1-31"

    if day and day.lower() not in WEEKDAYS:
        return f"Day must be one of: {', '.join(WEEKDAYS)}"

    return {
        "type": freq,
        "time": time,
        "day": day.lower() if day else None,
        "date": date,
    }
