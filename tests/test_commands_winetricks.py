"""The Commands window's Winetricks and its re-check (decision 19)."""
import json
import os
import sys
import time
import types

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

import AffinityLinuxManager as app
from affinity_manager import commands, liveness
from affinity_manager.setup import catalog, store

QAPP = QApplication.instance() or QApplication(sys.argv)


def which_of(*present):
    return lambda name: f"/usr/bin/{name}" if name in present else None


def prefix_with_wine(tmp_path):
    prefix = tmp_path / "Work"
    wine = tmp_path / "wine" / "bin"
    wine.mkdir(parents=True)
    (wine / "wine").write_text("#!")
    prefix.mkdir()
    (prefix / "Affinity-on-Linux-Wine").symlink_to(wine.parent)
    return prefix


def test_the_pinned_copy_with_its_window(tmp_path):
    prefix = prefix_with_wine(tmp_path)
    script = tmp_path / "tricks" / "winetricks"
    c = commands.winetricks_command(prefix, {"WINEPREFIX": str(prefix)}, which_of("zenity"), script)
    # R81: the store's copy is read-only, so bash runs it.
    assert c is not None and c.argv == ["bash", str(script)] and c.changes
    assert c.env["WINE"] == str(prefix / "Affinity-on-Linux-Wine" / "bin" / "wine")
    assert c.env["WINEPREFIX"] == str(prefix)
    assert c.detail.startswith("The manager's pinned winetricks")


def test_without_zenity_or_kdialog_a_terminal_for_the_prefix(tmp_path):
    prefix = prefix_with_wine(tmp_path)
    script = tmp_path / "tricks" / "winetricks"
    c = commands.winetricks_command(prefix, {"WINEPREFIX": str(prefix)}, which_of("konsole"), script)
    assert c is not None and c.label == "Winetricks (in a terminal)"
    assert c.argv[:3] == ["/usr/bin/konsole", "-e", "env"]
    path = next(a for a in c.argv if a.startswith("PATH="))
    assert path.startswith(f"PATH={prefix / 'Affinity-on-Linux-Wine' / 'bin'}:")
    assert f"WINEPREFIX={prefix}" in c.argv and c.argv[-3:-1] == ["bash", "-c"]
    assert f"winetricks() {{ bash {script} " in c.argv[-1]       # R81
    assert "zenity or kdialog" in c.detail


def test_without_a_terminal_it_says_to_copy_the_line(tmp_path):
    prefix = prefix_with_wine(tmp_path)
    script = tmp_path / "tricks" / "winetricks"
    c = commands.winetricks_command(prefix, {}, which_of(), script)
    assert c is not None and c.argv == ["bash", str(script)] and "copy this line" in c.detail


def test_the_systems_only_when_the_pinned_one_is_not_there(tmp_path):
    prefix = prefix_with_wine(tmp_path)
    c = commands.winetricks_command(prefix, {}, which_of("winetricks", "zenity"))
    assert c is not None and c.argv == ["/usr/bin/winetricks"] and "system's" in c.detail
    assert commands.winetricks_command(prefix, {}, which_of("zenity")) is None


def test_the_pinned_copy_is_found_in_the_store():
    art = catalog.load()["winetricks"]
    assert commands.pinned_winetricks() is None
    where = store.path_for(art)
    where.mkdir(parents=True)
    (where / "winetricks").write_text("#!/bin/sh\n")
    (where / store.MARKER).write_text(json.dumps({"sha256": art.sha256}))
    assert commands.pinned_winetricks() == where / "winetricks"


def test_the_prefix_is_checked_again_once_the_tool_closed_and_wine_is_quiet(tmp_path, monkeypatch):
    path = tmp_path / "Work"
    refreshed = []
    w = types.SimpleNamespace(
        TOOL_SETTLE=30, TOOL_POLL_MS=10,
        state_panel=types.SimpleNamespace(_prefix=path, refresh=lambda: refreshed.append(True)),
        status=types.SimpleNamespace(setText=lambda _t: None))
    state = {"now": liveness.LEFTOVERS}
    monkeypatch.setattr(app.liveness, "scan", lambda _p: types.SimpleNamespace(state=state["now"]))
    running = {"code": None}
    process = types.SimpleNamespace(poll=lambda: running["code"])
    app.ManagerWindow.watch_tool(w, {"name": "Work", "path": str(path)}, process, "Wine configuration")

    def spin(seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            QAPP.processEvents()
    spin(0.1)
    assert refreshed == []                      # still open
    running["code"] = 0
    spin(0.1)
    assert refreshed == []                      # closed, but the wineserver is still writing
    state["now"] = liveness.QUIET
    spin(0.1)
    assert refreshed == [True] and not w._tool_watchers


def test_with_no_wine_of_its_own_it_says_the_systems_and_asks(tmp_path):
    # R57: WINE was left unset, so the system's Wine ran, and the row still
    # said "on this prefix's Wine".
    prefix = tmp_path / "Work"
    prefix.mkdir()
    script = tmp_path / "tricks" / "winetricks"
    c = commands.winetricks_command(prefix, {}, which_of("zenity"), script)
    assert c is not None and "WINE" not in c.env and c.risky
    assert "system's Wine" in c.detail and "on this prefix's Wine" not in c.detail
