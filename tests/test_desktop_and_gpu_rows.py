"""The state panel shows the GPU actually used and the menu and Default
state (R21; decisions 13 and 15)."""
import json

from affinity_manager import defaultentry, desktopentry
from affinity_manager.setup import checks
from affinity_manager.setup.engine import Context, State


def test_the_gpu_row_says_what_the_last_start_used(tmp_path, monkeypatch):
    prefix = tmp_path / "Work"
    prefix.mkdir()
    folder = tmp_path / "startchecks"
    folder.mkdir()
    (folder / "Work-2026-12-15T101500.json").write_text(json.dumps({
        "prefix": str(prefix), "started": "2026-12-15T10:15:00",
        "findings": [{"what": "Vulkan", "state": "ok", "detail": "Vulkan runs on the Intel driver."},
                     {"what": "GPU", "state": "ok", "detail": "Affinity holds the GPU through i915."}]}))
    ctx = Context(prefix=prefix, options={"startchecks": folder})
    assert checks.last_used_gpu(ctx) == "last start (2026-12-15 10:15): Vulkan on Intel, through i915"
    assert checks.last_used_gpu(Context(prefix=prefix)) == ""
    # The row itself: Status is frozen, so the line is added to a copy.
    gpu = next(c for c in checks.components() if c.key == "gpu")
    monkeypatch.setattr(checks.GpuCheck, "_status", lambda self, ctx: checks.Status(State.OK, "Intel Arc"))
    assert gpu.status(ctx).detail == ("Intel Arc; last start (2026-12-15 10:15): Vulkan on Intel, "
                                      "through i915")


def test_the_menu_and_default_row(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    work, other = tmp_path / "Work", tmp_path / "Other"
    work.mkdir()
    other.mkdir()
    apps = desktopentry.applications_dir()
    apps.mkdir(parents=True)
    row = next(c for c in checks.components() if c.key == "desktop")
    st = row.status(Context(prefix=work))
    assert st.state is State.OK and not st.action
    assert st.detail == "not the Default; no menu entry of its own"
    defaultentry.main_entry().write_text(f"[Desktop Entry]\nExec=env WINEPREFIX={work} wine x %F\n")
    (apps / "affinity-work.desktop").write_text(
        f"[Desktop Entry]\nExec=env WINEPREFIX={work} wine x\n{desktopentry.MARKER}=Work\n")
    st = row.status(Context(prefix=work))
    assert st.detail.startswith("the Default") and st.detail.endswith("has its own menu entry")
    assert row.status(Context(prefix=other)).values == {"default": False, "menu": False}
