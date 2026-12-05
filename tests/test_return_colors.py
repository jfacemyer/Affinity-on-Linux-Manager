"""docs/return-colors.py, the optional Return Colors helper (decision 12).
Wine and rafcol are stood in for; the real run is a manual test."""
import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "return_colors", Path(__file__).resolve().parent.parent / "docs" / "return-colors.py")
assert SPEC is not None and SPEC.loader is not None
rc = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(rc)

GRAY = b"MZ gray icons"
COLOR = b"MZ colored icons"


@pytest.fixture
def prefix(tmp_path, monkeypatch):
    p = tmp_path / "Work"
    app = p / rc.APP
    app.mkdir(parents=True)
    (app / rc.DLL).write_bytes(GRAY)
    (app / "Affinity.exe").write_bytes("ProductVersion\0".encode("utf-16-le")
                                       + "3.3.3.5004".encode("utf-16-le"))
    wine = tmp_path / "wine" / "bin"
    wine.mkdir(parents=True)
    (wine / "wine").write_text("#!/bin/sh\n")
    (p / "Affinity-on-Linux-Wine").symlink_to(wine.parent)
    monkeypatch.setattr(rc, "busy", lambda _p: [])
    monkeypatch.setattr(rc, "fetch_rafcol", lambda: tmp_path / "rafcol.exe")
    runs = []

    def fake_rafcol(pfx, wine_bin, exe):
        runs.append((pfx, wine_bin, exe))
        (pfx / rc.APP / rc.DLL).write_bytes(COLOR)
        return ('Merged v2 resource "a".\nMerged v2 resource "b".\n'
                'Failed to resolve v2 resource "c".\n')
    monkeypatch.setattr(rc, "run_rafcol", fake_rafcol)
    RUNS[str(p)] = runs
    return p


RUNS: dict[str, list] = {}


def runs(prefix):
    return RUNS[str(prefix)]


def dll(prefix):
    return prefix / rc.APP / rc.DLL


def test_colorize_keeps_the_original_first_then_records_both(prefix, capsys):
    rc.colorize(prefix)
    assert dll(prefix).read_bytes() == COLOR and len(runs(prefix)) == 1
    folder = rc.backup_root(prefix) / hashlib.sha256(GRAY).hexdigest()[:16]
    assert (folder / rc.KEPT).read_bytes() == GRAY
    note = json.loads((folder / rc.NOTE).read_text())
    assert note["affinity"] == "3.3.3.5004" and note["colored"] == hashlib.sha256(COLOR).hexdigest()
    assert rc.backup_root(prefix).parent == prefix.parent          # beside the prefix
    out = capsys.readouterr().out
    assert "Colored 2 icon images. 1 has no version 2 image" in out
    assert (folder / "rafcol.log").is_file()


def test_colorize_twice_does_not_run_again(prefix, capsys):
    rc.colorize(prefix)
    rc.colorize(prefix)
    assert len(runs(prefix)) == 1 and "colored already" in capsys.readouterr().out


def test_restore_puts_the_original_back_and_keeps_it(prefix):
    rc.colorize(prefix)
    rc.restore(prefix)
    assert dll(prefix).read_bytes() == GRAY
    assert rc.state(prefix)[0] == "original"
    assert any(rc.backup_root(prefix).rglob(rc.KEPT))


def test_restore_refuses_after_an_affinity_update(prefix):
    """An older build's DLL in a newer Affinity would break it."""
    rc.colorize(prefix)
    dll(prefix).write_bytes(b"MZ the next Affinity's gray icons")
    with pytest.raises(rc.Refused, match="updated"):
        rc.restore(prefix)
    assert dll(prefix).read_bytes() == b"MZ the next Affinity's gray icons"


def test_after_an_update_colorize_keeps_a_second_original(prefix):
    rc.colorize(prefix)
    dll(prefix).write_bytes(b"MZ next build")
    rc.colorize(prefix)
    assert len(rc.notes(prefix)) == 2


def test_nothing_happens_while_something_runs_in_the_prefix(prefix, monkeypatch):
    monkeypatch.setattr(rc, "busy", lambda _p: ["4242 Affinity.exe"])
    with pytest.raises(rc.Refused, match="close Affinity"):
        rc.colorize(prefix)
    assert dll(prefix).read_bytes() == GRAY and runs(prefix) == []


def test_only_the_prefixs_own_wine(prefix):
    (prefix / "Affinity-on-Linux-Wine").unlink()
    with pytest.raises(rc.Refused, match="own"):
        rc.colorize(prefix)
    assert runs(prefix) == []


def test_a_rafcol_that_changes_nothing_is_reported(prefix, monkeypatch):
    monkeypatch.setattr(rc, "run_rafcol", lambda *_a: "Failed to back up current Serif.Affinity.dll.")
    with pytest.raises(rc.Refused, match="changed nothing"):
        rc.colorize(prefix)
    assert rc.state(prefix)[0] == "other"


def test_no_affinity_no_run(tmp_path):
    with pytest.raises(rc.Refused, match="no Affinity"):
        rc.colorize(tmp_path / "empty")


def test_main_without_a_prefix_lists_candidates(prefix, monkeypatch, capsys):
    monkeypatch.setenv("AFFINITY_MANAGER_HOME", str(prefix.parent))
    assert rc.main([]) == 2
    assert str(prefix) in capsys.readouterr().out
    assert rc.main(["--status", str(prefix)]) == 0
