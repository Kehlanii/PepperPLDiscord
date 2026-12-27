from __future__ import annotations

import datetime
import logging

import pytest

from utils.deal import Deal
from utils.words import STARTING_WORDS, DigestWords, words_for

PARTS = "podzespoly-komputerowe"
FLIGHTS = "bilety-lotnicze"


def make_deal(title: str, category: str | None = None) -> Deal:
    return Deal(
        thread_id=1400001,
        title=title,
        link="https://www.pepper.pl/promocje/okazja-1400001",
        posted_at=datetime.datetime(2027, 1, 12, 9, 0, tzinfo=datetime.timezone.utc),
        category=category,
    )


@pytest.mark.parametrize(
    ("text", "include", "exclude"),
    [
        pytest.param("ryzen", ("ryzen",), (), id="one"),
        pytest.param(" ryzen ,kart graficzn", ("ryzen", "kart graficzn"), (), id="spaces"),
        pytest.param("ryzen,, ,rtx,", ("ryzen", "rtx"), (), id="empty_ones"),
        pytest.param("Płyta, plyta, PŁYTA, rtx", ("Płyta", "rtx"), (), id="repeated"),
        pytest.param("-laptop, ryzen, - mac book", ("ryzen",), ("laptop", "mac book"), id="exclude"),
        pytest.param("ryzen, -laptop, -Laptop", ("ryzen",), ("laptop",), id="repeated_exclude"),
        pytest.param("ryzen, --laptop", ("ryzen",), ("-laptop",), id="one_dash_only"),
        pytest.param("wi-fi", ("wi-fi",), (), id="dash_inside"),
    ],
)
def test_parse(text: str, include: tuple[str, ...], exclude: tuple[str, ...]) -> None:
    words = DigestWords.parse(text)
    assert words == DigestWords(include, exclude), f"parse({text!r}) gave {words}"
    assert DigestWords.parse(words.text) == words, f"{words.text!r} is read differently"


def test_text_lists_the_excluded_phrases_last() -> None:
    assert DigestWords.parse("-c,a,b").text == "a, b, -c"


NOTHING = "Words need at least one phrase to look for."
NO_LETTER = "Each phrase needs at least one letter or digit."
LONG_PHRASE = "Each phrase may have at most 100 characters."
LONG_TEXT = "Words may have at most 1000 characters."


@pytest.mark.parametrize(
    ("text", "message"),
    [
        pytest.param("", NOTHING, id="empty"),
        pytest.param(" , ,", NOTHING, id="only_commas"),
        pytest.param("-laptop", NOTHING, id="only_exclude"),
        pytest.param("ryzen, !!!", NO_LETTER, id="punctuation"),
        pytest.param("ryzen, -", NO_LETTER, id="lone_dash"),
        pytest.param("a" * 101, LONG_PHRASE, id="phrase_101"),
        pytest.param("ryzen, -" + "a" * 101, LONG_PHRASE, id="exclude_101"),
        pytest.param("ryzen" + " " * 996, LONG_TEXT, id="text_1001"),
        pytest.param(",".join(f"a{i:03}" for i in range(200)), LONG_TEXT, id="stored_over_1000"),
    ],
)
def test_parse_refuses(text: str, message: str) -> None:
    with pytest.raises(ValueError, match=".") as caught:
        DigestWords.parse(text)
    assert str(caught.value) == message


def test_parse_accepts_the_longest_text_and_phrase() -> None:
    phrases = [f"{i:02}" + "a" * 98 for i in range(9)]
    text = ", ".join([*phrases, "b" * 82])
    assert len(text) == 1000, f"the text has {len(text)} characters"
    assert DigestWords.parse(text).text == text


@pytest.mark.parametrize(
    ("slug", "title", "category", "expected"),
    [
        (PARTS, "Karta graficzna RTX 5070", "Elektronika", True),
        (PARTS, "Karta graficzna Intel Arc", None, True),
        (PARTS, "Płyta główna B650", None, True),
        (PARTS, "Pamięć RAM 32GB", None, True),
        (PARTS, "Obudowa ATX", None, True),
        (PARTS, "Chłodzenie wodne", None, True),
        (PARTS, "Zestaw Wentylatorów ARCTIC P12 Pro LN (5 sztuk)", None, True),
        (PARTS, "Wentylator be quiet! Pure Wings 3 120mm PWM", None, True),
        (PARTS, "Wentylator stojący 45W biały", None, False),
        (PARTS, "Laptop Lenovo Ryzen 7 RTX 4060", None, False),
        (PARTS, "Karta podarunkowa", None, False),
        (FLIGHTS, "Lot do Rzymu", "Podróże", True),
        (
            FLIGHTS,
            "Peru w kwietniu z Wrocławia z bagażem rejestrowanym za 2169 zł",
            "Podróże",
            True,
        ),
        (
            FLIGHTS,
            "Peru w kwietniu z Wrocławia z bagażem rejestrowanym za 2169 zł",
            "Elektronika",
            False,
        ),
        (FLIGHTS, "Lot do Rzymu", "podroze", True),
        (FLIGHTS, "Hotel w Rzymie", "Podróże", False),
        (FLIGHTS, "Lotniczy fotel do symulatora", "Gaming", False),
        (FLIGHTS, "Tani lot", None, False),
    ],
)
def test_starting_words(slug: str, title: str, category: str | None, expected: bool) -> None:
    got = STARTING_WORDS[slug].matches(make_deal(title, category))
    assert got is expected, f"{slug} gave {got} for {title!r} in {category!r}"


@pytest.mark.parametrize("slug", list(STARTING_WORDS))
def test_starting_words_can_be_parsed(slug: str) -> None:
    words = STARTING_WORDS[slug]
    again = DigestWords.parse(words.text)
    assert (again.include, again.exclude) == (words.include, words.exclude)


def test_words_for_prefers_the_own_words() -> None:
    assert words_for(PARTS, "lampa") == DigestWords(("lampa",))
    assert words_for("lampy", "lampa") == DigestWords(("lampa",))
    assert words_for(PARTS, None) == STARTING_WORDS[PARTS]
    assert words_for("lampy", None) is None


@pytest.mark.parametrize("slug", [PARTS, "lampy"])
def test_words_for_reports_unreadable_stored_words(
    slug: str, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="PepperBot.Words"):
        assert words_for(slug, "-laptop") == STARTING_WORDS.get(slug)
    [record] = caplog.records
    assert record.levelno == logging.ERROR, f"logged at {record.levelname}"
    assert record.getMessage() == f"Stored words of {slug} cannot be read: {NOTHING}"


@pytest.mark.parametrize(
    ("slug", "title", "expected"),
    [
        (PARTS, "Procesor AMD", True),
        (PARTS, "AMD Ryzen 7 9800X3D", True),
        (PARTS, "Intel Core Ultra 7 265K", True),
        (PARTS, "MSI GeForce 5070", True),
        (PARTS, "ASUS RTX 5070", True),
        (PARTS, "Sapphire Radeon 9070", True),
        (PARTS, "Kingston Fury DDR4 16GB", True),
        (PARTS, "Kingston Fury DDR5 32GB", True),
        (PARTS, "Samsung 990 SSD 2TB", True),
        (PARTS, "Lexar NM790 NVMe 2TB", True),
        (PARTS, "Dysk Toshiba HDD 8TB", True),
        (PARTS, "Zasilacz 650W", True),
        (PARTS, "Notebook Dell SSD 1TB", False),
        (PARTS, "MacBook Air SSD 512GB", False),
        (PARTS, "ThinkPad E14 SSD 512GB", False),
        (FLIGHTS, "Malta, wylot z Katowic", True),
        (FLIGHTS, "Ryanair wyprzedaż", True),
        (FLIGHTS, "Wizz Air wyprzedaż", True),
        (FLIGHTS, "Samolotem do Oslo", True),
    ],
)
def test_each_starting_word_counts(slug: str, title: str, expected: bool) -> None:
    category = "Podróże" if slug == FLIGHTS else None
    assert STARTING_WORDS[slug].matches(make_deal(title, category)) is expected
