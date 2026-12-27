import logging

import discord

from .config import Config
from .deal import Deal

logger = logging.getLogger("PepperBot.Embeds")


def temperature_icon(temp: int) -> str:
    if temp >= 500:
        return "🌋"
    if temp >= 100:
        return "🔥"
    if temp > 0:
        return "👍"
    return "❄️"


def cut(text: str, width: int) -> str:
    line = " ".join(text.split())
    return line if len(line) <= width else line[: width - 1] + "…"


def short_link(deal: Deal, limit: int) -> str:
    if len(deal.link) <= limit:
        return deal.link
    return f"{Config.BASE_URL}/share-deal/{deal.thread_id}"


async def safe_delete(message: discord.Message) -> None:
    """Best-effort message deletion. Silently eats permission/404 errors."""
    try:
        await message.delete()
    except (discord.Forbidden, discord.NotFound):
        pass
    except Exception as e:
        logger.debug("Could not delete message: %s", e)
