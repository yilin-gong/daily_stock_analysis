"""Verify the persisted identity of the US universe and its actual daily-bar coverage."""

import sys
from datetime import date
from hashlib import sha256
from types import SimpleNamespace

import pandas as pd

from railway.screening_us_snapshot import _download


def test_snapshot_fingerprints_use_actual_membership(monkeypatch):
    previous, session = date(2026, 12, 2), date(2026, 12, 3)
    bars = pd.DataFrame({"Close": [10.0, 11.0], "Volume": [300, 350]}, index=[previous, session])
    incomplete = bars.iloc[:1]
    data = {"BRK-B": bars, "XYZ": incomplete, "AIR": bars}
    provider = SimpleNamespace(download=lambda *args, **kwargs: pd.concat(data, axis=1))
    monkeypatch.setitem(sys.modules, "yfinance", provider)
    first = _download(("BRK-B", "XYZ", "AIR"), session, previous)
    reordered = _download(("AIR", "XYZ", "BRK-B"), session, previous)
    assert first.attrs == reordered.attrs
    assert first.attrs["snapshot_universe_fingerprint"] == sha256(b"AIR\nBRK.B\nXYZ").hexdigest()
    assert first.attrs["snapshot_coverage_fingerprint"] == sha256(b"AIR\nBRK.B").hexdigest()
    assert first.attrs["snapshot_universe_count"] == 3 and len(first) == 2

    data.update({"AIR": incomplete, "XYZ": bars})
    second = _download(("BRK-B", "XYZ", "AIR"), session, previous)
    assert len(second) == len(first)
    assert second.attrs["snapshot_universe_fingerprint"] == first.attrs["snapshot_universe_fingerprint"]
    assert second.attrs["snapshot_coverage_fingerprint"] != first.attrs["snapshot_coverage_fingerprint"]
