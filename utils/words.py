from __future__ import annotations

import logging
from dataclasses import dataclass

from .deal import Deal
from .phrases import MAX_PHRASE, fold, matches, phrase_problem

logger = logging.getLogger("PepperBot.Words")

MAX_WORDS_TEXT = 1000
_TOO_LONG = f"Words may have at most {MAX_WORDS_TEXT} characters."
_PHRASE_PROBLEMS = {
    "too_long": f"Each phrase may have at most {MAX_PHRASE} characters.",
    "no_words": "Each phrase needs at least one letter or digit.",
}


@dataclass(frozen=True)
class DigestWords:
    include: tuple[str, ...]
    exclude: tuple[str, ...] = ()
    category: str | None = None

    @classmethod
    def parse(cls, text: str) -> DigestWords:
        if len(text) > MAX_WORDS_TEXT:
            raise ValueError(_TOO_LONG)
        include: dict[str, str] = {}
        exclude: dict[str, str] = {}
        for part in text.split(","):
            phrase = part.strip()
            if not phrase:
                continue
            target = include
            if phrase.startswith("-"):
                phrase = phrase[1:].strip()
                target = exclude
            problem = phrase_problem(phrase)
            if problem is not None:
                raise ValueError(_PHRASE_PROBLEMS[problem])
            target.setdefault(fold(phrase), phrase)
        if not include:
            raise ValueError("Words need at least one phrase to look for.")
        words = cls(tuple(include.values()), tuple(exclude.values()))
        # "a,b" is stored as "a, b", which must stay readable
        if len(words.text) > MAX_WORDS_TEXT:
            raise ValueError(_TOO_LONG)
        return words

    @property
    def text(self) -> str:
        return ", ".join([*self.include, *(f"-{phrase}" for phrase in self.exclude)])

    def matches(self, deal: Deal) -> bool:
        if self.category is not None and fold(deal.category or "") != fold(self.category):
            return False
        if any(matches(phrase, deal.title) for phrase in self.exclude):
            return False
        return any(matches(phrase, deal.title) for phrase in self.include)


STARTING_WORDS: dict[str, DigestWords] = {
    "podzespoly-komputerowe": DigestWords(
        include=(
            "procesor",
            "ryzen",
            "core ultra",
            "kart graficzn",
            "geforce",
            "rtx",
            "radeon",
            "płyt główn",
            "pamię ram",
            "ddr4",
            "ddr5",
            "ssd",
            "nvme",
            "dysk hdd",
            "zasilacz",
            "obudow",
            "chłodzeni",
            "wentylator pwm",
            "wentylator arctic",
        ),
        exclude=("laptop", "notebook", "macbook", "thinkpad"),
    ),
    "bilety-lotnicze": DigestWords(
        include=("lot", "wylot", "ryanair", "wizz", "samolot", "bagaż rejestrowan"),
        category="Podróże",
    ),
}


def words_for(slug: str, text: str | None) -> DigestWords | None:
    """The digest's own words, else the starting list of its slug."""
    if text is not None:
        try:
            return DigestWords.parse(text)
        except ValueError as exc:
            logger.error("Stored words of %s cannot be read: %s", slug, exc)
    return STARTING_WORDS.get(slug)
