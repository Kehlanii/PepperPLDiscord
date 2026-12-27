from __future__ import annotations

import pytest

from utils.phrases import MAX_PHRASE, fold, matches, phrase_problem, rejection, says_free


@pytest.mark.parametrize("text", ["SŁUCHAWKI", "słuchawki", "sluchawki"])
def test_fold_drops_case_and_diacritics(text: str) -> None:
    assert fold(text) == "sluchawki", f"fold({text!r}) gave {fold(text)!r}"


@pytest.mark.parametrize(
    ("phrase", "expected"),
    [
        pytest.param("a" * MAX_PHRASE, None, id="exactly_100"),
        pytest.param(f"  {'a' * MAX_PHRASE}  ", None, id="spaces_do_not_count"),
        pytest.param("a" * (MAX_PHRASE + 1), "too_long", id="101"),
        pytest.param("", "no_words", id="empty"),
        pytest.param("!!! & -", "no_words", id="punctuation"),
        pytest.param("_", "no_words", id="underscore"),
        pytest.param("7", None, id="digit"),
    ],
)
def test_phrase_problem(phrase: str, expected: str | None) -> None:
    got = phrase_problem(phrase)
    assert got == expected, f"phrase_problem({phrase!r}) gave {got!r}, expected {expected!r}"


@pytest.mark.parametrize(
    ("phrase", "title", "expected"),
    [
        ("rzym", "Loty do Rzymu", True),
        ("rzym", "Wakacje na Krzymie", False),
        ("claude", "Kod (Claude Pro)", True),
        ("4070", "RTX4070", False),
        ("4070", "RTX 4070", True),
        ("rtx", "karta_rtx", True),
        ("SŁUCHAWKI", "Sluchawki Sony", True),
        ("sluchawki", "Słuchawki Sony", True),
        ("dysk samsung", "Samsung 990 Pro dysk SSD", True),
        ("dysk samsung", "Dysk Crucial", False),
        ("usb-c", "Kabel USB-C 2 m", True),
        ("usb-c", "Kabel USB–C", True),
        ("usb-c", "Hub USBC", True),
        ("usb-c", "USB Cable", False),
        ("usb-c", "USB C", False),
        ("wi-fi", "Router WiFi 6", True),
        ("ryzen,", "Ryzen 7", True),
        ('("ryzen")', "Ryzen 7", True),
        ("lego & duplo", "Duplo i LEGO", True),
        ("lego -", "Klocki LEGO", True),
        ("c++", "Kurs C++ od zera", True),
        ("c++", "Kurs C od zera", False),
        ("50%", "Rabat 50% na wszystko", True),
        ("50%", "Rabat 50 zł", False),
        (".", "cokolwiek.", False),
        ("(", "a (b)", False),
        ("[a", "Ananas", True),
        ("[a", "Banan", False),
        (".*", "cokolwiek", False),
        ("\\d", "Ryzen 7", False),
        ("\\d", "Model \\d", True),
        ("r.zen", "Ryzen", False),
        ("ryzen", "", False),
        ("", "Ryzen", False),
    ],
)
def test_matches(phrase: str, title: str, expected: bool) -> None:
    got = matches(phrase, title)
    assert got is expected, f"matches({phrase!r}, {title!r}) gave {got}, expected {expected}"


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Gra za darmo", True),
        ("Darmowa dostawa", True),
        ("BEZPŁATNY kurs", True),
        ("Kubek gratis", True),
        ("Free game", True),
        ("Sugar-free", True),
        ("Freelander", False),
        ("Procesor Ryzen 7", False),
        ("", False),
    ],
)
def test_says_free(title: str, expected: bool) -> None:
    got = says_free(title)
    assert got is expected, f"says_free({title!r}) gave {got}, expected {expected}"


@pytest.mark.parametrize(
    ("max_price", "price", "title", "expected"),
    [
        (None, 500.0, "Ryzen", None),
        (None, None, "Ryzen", None),
        (100.0, 90.0, "Ryzen", None),
        (100.0, 100.0, "Ryzen", None),
        (100.0, 0.0, "Ryzen", None),
        (0.0, 0.0, "Ryzen", None),
        (0.0, 1.0, "Ryzen", "price 1 zł is over the cap of 0 zł"),
        (100.0, 150.0, "Ryzen", "price 150 zł is over the cap of 100 zł"),
        (100, 100.5, "Ryzen", "price 100.5 zł is over the cap of 100 zł"),
        (100.0, None, "Ryzen za darmo", None),
        (100.0, None, "Ryzen", "no price given and the alert has a cap of 100 zł"),
    ],
)
def test_rejection(
    max_price: float | None, price: float | None, title: str, expected: str | None
) -> None:
    got = rejection(max_price, price, title)
    assert got == expected, (
        f"rejection({max_price}, {price}, {title!r}) gave {got!r}, expected {expected!r}"
    )


@pytest.mark.parametrize(
    "phrase",
    [
        pytest.param("„ryzen”", id="polish_quotes"),
        pytest.param("“ryzen”", id="curly_quotes"),
        pytest.param("#ryzen", id="hash"),
        pytest.param("*ryzen*", id="stars"),
        pytest.param("-ryzen", id="dash"),
        pytest.param("ryzen/", id="slash"),
        pytest.param("ryzen\u200b", id="zero_width_space"),
    ],
)
def test_quotes_and_symbols_around_a_word_do_not_matter(phrase: str) -> None:
    assert matches(phrase, "AMD Ryzen 7"), f"{phrase!r} did not match 'AMD Ryzen 7'"


@pytest.mark.parametrize(
    ("phrase", "title", "expected"),
    [
        (".net", "Kurs .NET", True),
        ("c++", "Kurs C++", True),
        ("c++,", "Kurs C++", True),
        ("c++,", "Kurs C od zera", False),
        ("c#", "Kurs C#", True),
        ("c#", "Kurs C", False),
        ("50%", "Rabat 50%", True),
        ("50%!", "Rabat 50 zł", False),
        ("ryzen*", "AMD Ryzen 7", True),
        ("ryzen", "AMD Ry\u200bzen 7", True),
    ],
)
def test_only_a_suffix_of_the_word_is_kept(phrase: str, title: str, expected: bool) -> None:
    got = matches(phrase, title)
    assert got is expected, f"matches({phrase!r}, {title!r}) gave {got}, expected {expected}"


def test_rejection_names_the_holder_of_the_cap() -> None:
    got = rejection(100, None, "Procesor", holder="the digest")
    assert got == "no price given and the digest has a cap of 100 zł", f"got {got!r}"
