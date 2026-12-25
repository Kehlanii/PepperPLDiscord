from __future__ import annotations

from typing import Any

import pytest


def failing(reason: str) -> Any:
    return pytest.mark.xfail(strict=True, raises=AssertionError, reason=reason)
