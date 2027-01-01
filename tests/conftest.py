import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))


@pytest.fixture(autouse=True)
def quick_keys(monkeypatch):
    """Making a key is slow on purpose; the tests make thousands."""
    from stowlock.opal import drive
    monkeypatch.setitem(drive.SCRYPT, "n", 2)
