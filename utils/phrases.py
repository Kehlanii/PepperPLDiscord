import re
import unicodedata
from functools import lru_cache
from typing import Literal

from .pricing import price_text

MAX_PHRASE = 100
PhraseProblem = Literal["too_long", "no_words"]

_LETTERS = re.compile(r"[^\W_]+")
_WORD_START = r"(?<![^\W_])"
_INNER_PUNCTUATION = r"(?:[^\w\s]|_)*"
_SUFFIX = re.compile(r"[+#%]*")
_FREE_STEMS = ("darm", "bezplatn", "gratis")


def fold(text: str) -> str:
    lowered = unicodedata.normalize("NFKD", text).casefold()
    decomposed = unicodedata.normalize("NFKD", lowered)
    kept = (
        c
        for c in decomposed
        if not unicodedata.combining(c) and unicodedata.category(c) != "Cf"
    )
    return "".join(kept).replace("ł", "l")


_fold_title = lru_cache(maxsize=16384)(fold)


def phrase_problem(phrase: str) -> PhraseProblem | None:
    stripped = phrase.strip()
    if len(stripped) > MAX_PHRASE:
        return "too_long"
    if not any(c.isalnum() for c in stripped):
        return "no_words"
    return None


def _word_pattern(word: str) -> str:
    runs = list(_LETTERS.finditer(word))
    suffix = _SUFFIX.match(word, runs[-1].end())
    tail = suffix.group() if suffix else ""
    core = _INNER_PUNCTUATION.join(re.escape(run.group()) for run in runs)
    return _WORD_START + core + re.escape(tail)


@lru_cache(maxsize=1024)
def _patterns(phrase: str) -> tuple[re.Pattern[str], ...]:
    words = fold(phrase).split()
    return tuple(re.compile(_word_pattern(word)) for word in words if _LETTERS.search(word))


def matches(phrase: str, title: str) -> bool:
    patterns = _patterns(phrase)
    folded = _fold_title(title)
    return bool(patterns) and all(pattern.search(folded) for pattern in patterns)


def says_free(title: str) -> bool:
    words = _LETTERS.findall(_fold_title(title))
    return any(word == "free" or word.startswith(_FREE_STEMS) for word in words)


def rejection(
    max_price: float | None, price: float | None, title: str, *, holder: str = "the alert"
) -> str | None:
    """Why a price cap refuses the deal, or None when it passes."""
    if max_price is None:
        return None
    cap = price_text(float(max_price))
    if price is None:
        return None if says_free(title) else f"no price given and {holder} has a cap of {cap}"
    if price <= max_price:
        return None
    return f"price {price_text(float(price))} is over the cap of {cap}"
