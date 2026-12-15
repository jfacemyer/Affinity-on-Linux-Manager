"""A ManagerWindow with the Qt taken out.

Several things worth testing hang off _busy_start / _busy_step / _busy_done --
the durable operation record, and the operation lock -- and all of them are
bookkeeping rather than painting. Building the real window to reach them would
mean probing the real home directory and starting real threads, so the methods
are bound to a stand-in instead: real code, real registry, real lock, stubs
only where a widget would be.
"""
import shutil
import sys
import types
from pathlib import Path

import pytest

_which = shutil.which

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture(autouse=True)
def no_document_definitions(monkeypatch):
    """Making a prefix the Default also installs the document types into the
    real ~/.local/share. No test may do that; the ones about it get the real
    function from this fixture and stand in for what it calls."""
    from affinity_manager import defaultentry
    real = defaultentry.install_document_definitions
    monkeypatch.setattr(defaultentry, "install_document_definitions", lambda: [])
    return real


@pytest.fixture(autouse=True)
def no_real_icon_theme(tmp_path, monkeypatch):
    """Writing a menu entry lays Affinity's icon into ~/.local/share/icons
    when none is there (R25). Tests get a folder of their own."""
    from affinity_manager import exeicon
    monkeypatch.setattr(exeicon, "icons_dir", lambda: tmp_path / "icons" / "hicolor")


@pytest.fixture(autouse=True)
def no_real_desktop(tmp_path, monkeypatch):
    """Making a prefix the Default writes ~/Desktop/Affinity.desktop when the
    folder exists (R6). Tests get a Desktop that does not exist; the ones
    about it make it."""
    from affinity_manager import desktopentry
    monkeypatch.setattr(desktopentry, "desktop_copy",
                        lambda: tmp_path / "home" / "Desktop" / "Affinity.desktop")


@pytest.fixture(autouse=True)
def no_real_sign_in_handler(monkeypatch):
    """Starting or installing a prefix takes the affinity:// link when no
    handler works, which would write the real ~/.local/share. xdg-mime is
    made unable to say, which changes nothing; the tests about it pass their
    own query."""
    from affinity_manager import defaultentry
    monkeypatch.setattr(defaultentry, "query_default", lambda mime: None)


@pytest.fixture(autouse=True)
def no_real_store_cache_or_network(tmp_path, monkeypatch):
    """No test may reach the real base folder (its shared Wine store), the
    real download cache, or the network. A test once ran Update all on a bare
    prefix: it unpacked Wine into the real store from the cached download and
    started winetricks. With these, such a test fails at its first download
    instead."""
    import urllib.request

    from affinity_manager import registry
    monkeypatch.setenv(registry.ENV_BASE_DIR, str(tmp_path / "base-dir"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))

    def refuse(*_a, **_k):
        raise OSError("a test tried to reach the network")
    monkeypatch.setattr(urllib.request, "urlopen", refuse)


@pytest.fixture(autouse=True)
def no_real_window_tools(monkeypatch):
    """xdotool is installed here, and Serif's setup step looks for its window
    with it (raisewindow): no test may search, or activate, windows on the
    desktop of whoever runs the suite."""
    from affinity_manager.setup import raisewindow

    def refuse(argv):
        raise AssertionError(f"a test tried to run {argv[0]}")
    monkeypatch.setattr(raisewindow, "_run", refuse)
    monkeypatch.setattr(raisewindow.shutil, "which",
                        lambda name, *a, **k: None if name == "xdotool" else _which(name, *a, **k))


@pytest.fixture(autouse=True)
def no_real_affinity_release_files(tmp_path, monkeypatch):
    """The daily release answer and the versions seen are the manager's own
    files; a panel refresh in a test reads and writes them. Never the real
    ones."""
    from affinity_manager import affinityupdate
    monkeypatch.setattr(affinityupdate, "_cache", lambda: tmp_path / affinityupdate.CACHE_NAME)
    monkeypatch.setattr(affinityupdate, "_seen_path", lambda: tmp_path / affinityupdate.SEEN_NAME)


@pytest.fixture(autouse=True)
def host_has_every_library(monkeypatch):
    """The library check reads the real system (ldconfig, the Vulkan driver
    folders, /sys for GPUs). Tests get a computer that has everything, so a
    machine that runs them without a GPU or with fewer libraries gives the
    same answers; test_hostlibs passes its own facts, and gets the real
    functions from this fixture."""
    from affinity_manager import hostlibs
    real = types.SimpleNamespace(glibc_problem=hostlibs.glibc_problem, missing=hostlibs.missing,
                                 vulkan_missing=hostlibs.vulkan_missing)
    monkeypatch.setattr(hostlibs, "glibc_problem", lambda *a: None)
    monkeypatch.setattr(hostlibs, "missing", lambda *a, **k: [])
    monkeypatch.setattr(hostlibs, "vulkan_missing", lambda *a, **k: [])
    return real


@pytest.fixture
def window(tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from affinity_manager import oplock, prefixlog, registry
    monkeypatch.setattr(registry, "manager_dir", lambda: tmp_path)

    import AffinityLinuxManager as app
    monkeypatch.setattr(app.QApplication, "processEvents", staticmethod(lambda *a: None))

    managed = tmp_path / "Managed"
    (managed / "drive_c").mkdir(parents=True)
    (managed / "dosdevices").mkdir(parents=True)
    reg = registry.Registry(tmp_path / "prefixes.json")
    reg.entries = [{"name": "Managed", "path": str(managed)}]
    reg.save()

    # The lock is real -- it is in-process and has no Qt in it, so there is
    # nothing to stand in for. The caution row is not: a QWidget here would
    # drag the whole window in, and what these tests are about is the
    # bookkeeping.
    shown = []
    w = types.SimpleNamespace(
        reg=reg,
        lock=oplock.OperationLock(),
        lock_row=types.SimpleNamespace(show=lambda: shown.append(True),
                                       hide=lambda: shown.append(False)),
        lock_banner=types.SimpleNamespace(setText=lambda *_: None),
        status=types.SimpleNamespace(setText=lambda *_: None),
        progress=types.SimpleNamespace(
            setRange=lambda *_: None, setValue=lambda *_: None,
            show=lambda: None, hide=lambda: None, maximum=lambda: 0),
        BUSY_BUTTONS=(),
        _selection_changed=lambda: None,
        refresh=lambda: None,
    )
    for name in ("_busy_start", "_busy_step", "_busy_progress", "_show_step",
                 "_busy_done", "_sync_lock_ui", "_lock_tick"):
        setattr(w, name, types.MethodType(getattr(app.ManagerWindow, name), w))
    return w, reg, prefixlog
