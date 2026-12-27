from __future__ import annotations

import pytest

from utils.pricing import parse_cap, price_label


@pytest.mark.parametrize(
    ("price", "expected"),
    [(None, "price not given"), (0, "za darmo"), (100, "100 zł"), (99.5, "99.5 zł")],
)
def test_price_label(price: float | None, expected: str) -> None:
    assert price_label(price) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param("0", 0.0, id="zero"),
        pytest.param("100", 100.0, id="whole"),
        pytest.param("99.99", 99.99, id="dot_decimal"),
        pytest.param("99,99", 99.99, id="comma_decimal"),
        pytest.param("1.299", 1299.0, id="dot_thousands"),
        pytest.param("1,299", 1299.0, id="comma_thousands"),
        pytest.param("1 299", 1299.0, id="space_thousands"),
        pytest.param("1 299,50", 1299.5, id="space_thousands_decimal"),
        pytest.param("500zł", 500.0, id="currency"),
        pytest.param("500 ZŁ", 500.0, id="currency_upper"),
        pytest.param("500 pln", 500.0, id="currency_pln"),
        pytest.param("abc", None, id="letters"),
        pytest.param("", None, id="empty"),
        pytest.param("1e3", None, id="exponent"),
        pytest.param("nan", None, id="nan"),
        pytest.param("inf", None, id="inf"),
        pytest.param("-5", None, id="negative"),
        pytest.param("1.2345", None, id="too_many_decimals"),
        pytest.param("1 2", None, id="short_thousands"),
        pytest.param("1" + ",000" * 200, None, id="overflow"),
    ],
)
def test_parse_cap(text: str, expected: float | None) -> None:
    assert parse_cap(text) == expected, f"parse_cap({text!r}) gave {parse_cap(text)}"
