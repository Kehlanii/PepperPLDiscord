import logging
import os
from zoneinfo import ZoneInfo

logger = logging.getLogger("PepperBot.Config")


def _flight_setting(name: str, default: str, least: int, most: int | None = None) -> int | None:
    """None when the value cannot be used: a bad setting must not stop the bot."""
    text = os.getenv(name, "").strip() or default
    try:
        value = int(text)
    except ValueError:
        value = None
    if value is None or value < least or (most is not None and value > most):
        wanted = "a channel id" if most is None else f"a number from {least} to {most}"
        logger.error("%s=%r is not %s: no scheduled flight digest", name, text, wanted)
        return None
    return value


class Config:
    # Embed colors
    COLOR_PRIMARY = 0xFF6B35
    COLOR_SUCCESS = 0x00FF00
    COLOR_ERROR = 0xFF0000
    COLOR_WARNING = 0xFFA500
    COLOR_NEUTRAL = 0x808080

    DEFAULT_SEARCH_LIMIT = 7

    USER_AGENT = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    )
    BASE_URL = "https://www.pepper.pl"
    FEED_URL = f"{BASE_URL}/rss/wszystkie"
    GROUP_URL_TEMPLATE = f"{BASE_URL}/grupa/{{}}"
    TIMEZONE = ZoneInfo("Europe/Warsaw")

    # From .env with hardcoded fallback for backwards compat
    FLIGHT_CHANNEL_ID = _flight_setting("FLIGHT_CHANNEL_ID", "1448267942826475574", 1)
    FLIGHT_SCHEDULE_HOUR = _flight_setting("FLIGHT_SCHEDULE_HOUR", "8", 0, 23)

    WATCH_INTERVAL_MINUTES = 15

    # Category scheduling
    MAX_CATEGORIES_PER_GUILD = 20
    MAX_DEALS_PER_NOTIFICATION = 10
