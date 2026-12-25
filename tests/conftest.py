from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from support.sim import Sim


@pytest.fixture
def sim(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Sim]:
    instance = Sim(tmp_path, monkeypatch)
    try:
        yield instance
    finally:
        instance.close()
        if instance.faults:
            pytest.fail("harness faults:\n" + "\n".join(instance.faults))
