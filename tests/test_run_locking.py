import os

import pytest

from aegis.runs import locking
from aegis.runs.store import RunStore


def test_locking_platform_support_is_explicit(monkeypatch) -> None:
    monkeypatch.setattr(os, "name", "unsupported")
    with pytest.raises(locking.LockingUnavailableError, match="POSIX"):
        locking.require_supported_platform()


def test_store_reads_fail_closed_on_unsupported_platform(monkeypatch, tmp_path) -> None:
    store = RunStore(tmp_path / "state")
    monkeypatch.setattr(os, "name", "unsupported")
    with pytest.raises(locking.LockingUnavailableError, match="POSIX"):
        store.list()
