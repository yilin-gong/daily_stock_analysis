"""Keep open sessions usable without retaining previous entry points or accumulating assets."""

import json
from pathlib import Path

import pytest

from railway.package_release import ASSET_MANIFEST, _include_previous_assets


def test_previous_release_restores_only_its_own_versioned_assets(tmp_path: Path):
    release = tmp_path / "release"
    previous = release / "web-static" / "assets"
    previous.mkdir(parents=True)
    target = tmp_path / "target"
    target.mkdir()
    for name in ("BacktestPage-abcDEF01.js", "HomePage-0123ACDF.css", "BacktestPage-expired0.js"):
        (previous / name).write_text(name, encoding="utf-8")
    (release / ASSET_MANIFEST).write_text(json.dumps(["BacktestPage-abcDEF01.js", "HomePage-0123ACDF.css"]))
    _include_previous_assets(release, target)
    assert sorted(p.name for p in target.iterdir()) == ["BacktestPage-abcDEF01.js", "HomePage-0123ACDF.css"]
    assert (target / "BacktestPage-abcDEF01.js").read_bytes() == (previous / "BacktestPage-abcDEF01.js").read_bytes()


def test_legacy_package_never_overwrites_conflicting_hashed_content(tmp_path: Path):
    previous = tmp_path / "release" / "web-static" / "assets"
    previous.mkdir(parents=True)
    target = tmp_path / "target"
    target.mkdir()
    (previous / "BacktestPage-abcdefgh.js").write_bytes(b"previous")
    (previous / "settings.json").write_bytes(b"unversioned")
    _include_previous_assets(tmp_path / "release", target)
    assert not (target / "settings.json").exists()
    (target / "BacktestPage-abcdefgh.js").write_bytes(b"current")
    with pytest.raises(ValueError, match="Conflicting content"):
        _include_previous_assets(tmp_path / "release", target)
    assert (target / "BacktestPage-abcdefgh.js").read_bytes() == b"current"
