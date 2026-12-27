import logging
import math
import re

logger = logging.getLogger("PepperBot.Pricing")

_FREE_KEYWORDS = ("darm", "free", "bezpłatn")
_CURRENCY = re.compile(r"(?:zł|zl|pln)\s*$", re.IGNORECASE)
# three digits after a separator are thousands: "1.299" is not 1 zł
_THOUSANDS = re.compile(r"[1-9][0-9]{0,2}(?:[.,][0-9]{3})+")
_AMOUNT = re.compile(r"(?:[0-9]+|[1-9][0-9]{0,2}(?:\s[0-9]{3})+)(?:[.,][0-9]{1,2})?")


def parse_cap(text: str) -> float | None:
    amount = _CURRENCY.sub("", text).strip()
    if _THOUSANDS.fullmatch(amount):
        amount = re.sub("[.,]", "", amount)
    elif _AMOUNT.fullmatch(amount) is None:
        return None
    value = float("".join(amount.split()).replace(",", "."))
    return value if math.isfinite(value) else None


def price_text(value: float | None) -> str | None:
    if value is None:
        return None
    if value.is_integer():
        return f"{int(value)} zł"
    return f"{value} zł"


def price_label(price: float | None) -> str:
    if price is None:
        return "price not given"
    if price == 0:
        return "za darmo"
    return str(price_text(float(price)))


def parse_price(raw: str | None) -> float | None:
    """Parse Polish price string. Returns None if unparseable, 0.0 for free items."""
    if not raw:
        return None
    try:
        clean = (
            raw.lower()
            .replace("zł", "")
            .replace("pln", "")
            .replace("\xa0", "")
            .replace("\u202f", "")
            .replace(" ", "")
            .replace(",", ".")
            .strip()
        )
        if any(kw in clean for kw in _FREE_KEYWORDS):
            return 0.0
        return float(clean)
    except ValueError:
        logger.debug("Unparseable price: %s", raw)
        return None
