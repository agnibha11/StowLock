import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))


@pytest.fixture(autouse=True)
def quick_keys(monkeypatch):
    """Making a key is slow on purpose; the tests make thousands."""
    from stowlock.opal import drive
    monkeypatch.setitem(drive.SCRYPT, "n", 2)


@pytest.fixture(autouse=True)
def own_settings(monkeypatch, tmp_path_factory):
    """Nothing that a test does may end up in the settings or reports of the person who runs it."""
    place = tmp_path_factory.mktemp("own")
    for name in "CONFIG", "STATE":
        monkeypatch.setenv(f"XDG_{name}_HOME", str(place / name))
