from __future__ import annotations

import pytest

from utils.pricing import price_label


@pytest.mark.parametrize(
    ("price", "expected"),
    [(None, "price not given"), (0, "za darmo"), (100, "100 zł"), (99.5, "99.5 zł")],
)
def test_price_label(price: float | None, expected: str) -> None:
    assert price_label(price) == expected
