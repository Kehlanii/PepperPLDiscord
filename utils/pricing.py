import logging

logger = logging.getLogger("PepperBot.Pricing")

_FREE_KEYWORDS = ("darm", "free", "bezpłatn")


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
