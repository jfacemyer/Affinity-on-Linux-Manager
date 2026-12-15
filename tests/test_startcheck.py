"""Start and check, on a fake /proc: no Wine and no Affinity are started."""
import time
from pathlib import Path

import pytest

from affinity_manager import startcheck as sc

PID = 4242


def make_prefix(tmp_path: Path) -> Path:
    p = tmp_path / "prefix"
    app = p / "drive_c/Program Files/Affinity/Affinity"
    app.mkdir(parents=True)
    (app / "Affinity.exe").write_bytes(b"MZ")
    (app / "aol-loader.dll").write_bytes(b"MZ")
    log = p / "drive_c/users/me/AppData/Roaming/Affinity/Affinity/3.0/Log.txt"
    log.parent.mkdir(parents=True)
    return p


def fake_proc(tmp_path: Path, prefix: Path, maps: list[str], drm=("xe",), ticks=100) -> Path:
    root = tmp_path / "proc"
    (root).mkdir(exist_ok=True)
    (root / "stat").write_text("btime 1700000000\n")
    d = root / str(PID)
    (d / "fdinfo").mkdir(parents=True, exist_ok=True)
    (d / "comm").write_text("Affinity.exe\n")
    (d / "environ").write_bytes(b"USER=me\0WINEPREFIX=" + str(prefix).encode() + b"\0")
    set_ticks(root, ticks)
    (d / "maps").write_text("".join(
        f"7f0000{i:04x}-7f0001{i:04x} r--p 00000000 103:03 {i} {m}\n" for i, m in enumerate(maps)))
    for i, name in enumerate(drm):
        (d / "fdinfo" / str(10 + i)).write_text(f"pos:\t0\ndrm-driver:\t{name}\n")
    return root


def set_ticks(root: Path, ticks: int):
    fields = ["S"] + ["0"] * 10 + [str(ticks), "0"] + ["0"] * 6 + ["0", "100"]
    (root / str(PID) / "stat").write_text(f"{PID} (Affinity.exe) " + " ".join(fields) + "\n")


def good_maps(prefix: Path) -> list[str]:
    app = f"{prefix}/drive_c/Program Files/Affinity/Affinity"
    return [f"{app}/Affinity.exe", f"{app}/d3d12.dll", f"{app}/d3d12core.dll",
            "/usr/lib/libvulkan_intel.so", "/usr/lib/intel-opencl/libigdrcl.so",
            f"{app}/aol-loader.dll", f"{app}/aol/plugins/aol-fixes.dll"]


_APP = []


def _qapp():
    """One QApplication, kept: a temporary one is freed at once, and a widget
    made after that aborts the whole run."""
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    if not _APP:
        _APP.append(QApplication.instance() or QApplication([]))
    return _APP[0]


def states(findings):
    return {f.what: f.state for f in findings}


def test_a_good_start(tmp_path):
    p = make_prefix(tmp_path)
    root = fake_proc(tmp_path, p, good_maps(p))
    assert set(states(sc.evidence(p, PID, "", str(root))).values()) == {sc.OK}


@pytest.mark.parametrize("change, what, state", [
    (lambda m, p: [x.replace("Program Files/Affinity/Affinity/d3d12.dll", "windows/system32/d3d12.dll") for x in m],
     "vkd3d-proton", sc.PROBLEM),
    (lambda m, p: [x.replace("libvulkan_intel", "libvulkan_lvp") for x in m], "Vulkan", sc.PROBLEM),
    (lambda m, p: [x for x in m if "vulkan" not in x], "Vulkan", sc.UNKNOWN),
    (lambda m, p: [x for x in m if "aol-fixes" not in x], "Loader", sc.PROBLEM),
    (lambda m, p: [x for x in m if "aol-" not in x], "Loader", sc.PROBLEM),
    (lambda m, p: [x for x in m if "igdrcl" not in x], "OpenCL", sc.UNKNOWN),
])
def test_each_finding_reads_its_evidence(tmp_path, change, what, state):
    p = make_prefix(tmp_path)
    root = fake_proc(tmp_path, p, change(good_maps(p), p))
    assert states(sc.evidence(p, PID, "", str(root)))[what] == state


def test_opencl_off_is_read_from_the_log(tmp_path):
    p = make_prefix(tmp_path)
    root = fake_proc(tmp_path, p, good_maps(p))
    log = "[2026] [OpenCL] Not available\n"
    assert states(sc.evidence(p, PID, log, str(root)))["OpenCL"] == sc.PROBLEM


def test_no_gpu_device_is_unknown_not_fine(tmp_path):
    p = make_prefix(tmp_path)
    root = fake_proc(tmp_path, p, good_maps(p), drm=())
    assert states(sc.evidence(p, PID, "", str(root)))["GPU"] == sc.UNKNOWN


def test_any_affinity_anywhere_refuses(tmp_path):
    other = make_prefix(tmp_path / "other")
    root = fake_proc(tmp_path, other, [])
    started = []
    with pytest.raises(sc.Refused, match="already running"):
        sc.run(make_prefix(tmp_path), lambda: started.append(1), proc_root=str(root))
    assert started == []


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


def test_ready_needs_the_log_and_a_quiet_cpu(tmp_path, monkeypatch):
    p = make_prefix(tmp_path)
    root = fake_proc(tmp_path, p, good_maps(p))
    log = sc.log_path(p)
    clock = Clock()
    ticks = [100]

    def sleep(s):
        clock.sleep(s)
        if clock.t < 10:
            ticks[0] += 50                 # busy starting up
        if clock.t >= 5 and not log.exists():
            log.write_text("[t] Affinity\n")
        set_ticks(root, ticks[0])

    pid, ready, outcome = sc.wait_ready(p, time.time() - 1, proc_root=str(root), clock=clock, sleep=sleep)
    assert pid == PID and outcome == "Affinity is up."
    assert 10 <= ready <= 11


def test_closing_during_startup_is_reported(tmp_path):
    p = make_prefix(tmp_path)
    root = fake_proc(tmp_path, p, good_maps(p))
    clock = Clock()

    def sleep(s):
        clock.sleep(s)
        if clock.t >= 2:
            import shutil
            shutil.rmtree(root / str(PID))

    _pid, ready, outcome = sc.wait_ready(p, time.time(), proc_root=str(root), clock=clock, sleep=sleep)
    assert ready is None and outcome == "Affinity closed during startup."


def test_never_starting_times_out(tmp_path):
    p = make_prefix(tmp_path)
    root = tmp_path / "emptyproc"
    root.mkdir()
    (root / "stat").write_text("btime 1\n")
    clock = Clock()
    pid, _ready, outcome = sc.wait_ready(p, time.time(), proc_root=str(root), clock=clock,
                                        sleep=clock.sleep, timeout=20)
    assert pid is None and "did not start within 20 seconds" in outcome


def test_report_is_saved_with_its_date_and_summarized(tmp_path):
    r = sc.Report("/x/AffinityLinux_2026-12-02", "2026-12-04T18:00:00", pid=1, ready_after=19.0,
                  outcome="Affinity is up.", running=True, findings=[sc.Finding("Startup", sc.OK, "Ready after 19 seconds.")])
    path = sc.save(r, tmp_path)
    assert path.name == "AffinityLinux_2026-12-02-2026-12-04T180000.json"
    assert "Check done. You can close Affinity or keep using it." in sc.summary(r)


def test_harmless_renderer_line_is_not_an_error():
    text = "a DXRenderer.cpp(1014) E_NOTIMPL\nb Unhandled exception in X\n"
    assert sc.log_errors(text) == ["b Unhandled exception in X"]


def test_without_a_renderer_it_waits_longer(tmp_path):
    p = make_prefix(tmp_path)
    root = fake_proc(tmp_path, p, [m for m in good_maps(p) if "d3d12" not in m])
    sc.log_path(p).write_text("[t] Affinity\n")
    clock = Clock()

    def sleep(s):
        clock.sleep(s)
        set_ticks(root, 100)               # quiet from the start

    _pid, ready, _ = sc.wait_ready(p, time.time() - 1, proc_root=str(root), clock=clock, sleep=sleep)
    assert ready is not None and clock.t >= sc.QUIET_SECONDS_NO_RENDERER


def test_the_gpu_is_named_from_sys(tmp_path):
    p = make_prefix(tmp_path)
    root = fake_proc(tmp_path, p, good_maps(p))
    (root / str(PID) / "fdinfo" / "10").write_text("drm-driver:\ti915\ndrm-pdev:\t0000:0b:00.0\n")
    dev = tmp_path / "sys/bus/pci/devices/0000:0b:00.0"
    dev.mkdir(parents=True)
    (dev / "vendor").write_text("0x8086\n")
    (dev / "device").write_text("0x56a1\n")
    assert sc._gpu_drivers(PID, str(root), str(tmp_path / "sys")) == [
        "i915, Intel GPU 0000:0b:00.0 (8086:56a1)"]


def test_wine_color_profile_and_tablet_lines_are_not_errors():
    text = ("x ColourProfileManager.cpp(229): WcsGetUsePerUserProfiles error 120\n"
            "y Wintab: Failed to create tablet context\n")
    assert sc.log_errors(text) == []


def test_the_panel_shows_the_last_saved_check(tmp_path):
    _qapp()
    from affinity_manager.statepanel import StatePanel
    panel = StatePanel()
    panel.reports = tmp_path
    panel._prefix = tmp_path / "AffinityLinux_2026-12-02"
    assert panel.last_start_check() == ""
    for when, state in (("2026-12-03T10:00:00", sc.PROBLEM), ("2026-12-04T18:09:42", sc.OK)):
        sc.save(sc.Report(str(panel._prefix), when, findings=[sc.Finding("GPU", state, "")]), tmp_path)
    assert panel.last_start_check() == "Last started and checked 2026-12-04 18:09: all OK"


def test_the_panel_holds_its_buttons_while_an_operation_runs():
    _qapp()
    from affinity_manager.statepanel import StatePanel
    panel = StatePanel()
    panel.update_all.setEnabled(True)
    panel.set_busy(True)
    assert not panel.update_all.isEnabled() and not panel.start_button.isEnabled()


def test_a_crash_during_startup_is_a_problem(tmp_path):
    p = make_prefix(tmp_path)
    root = tmp_path / "proc"
    root.mkdir()
    (root / "stat").write_text("btime 1\n")              # Affinity was seen, and is gone
    report = sc.run(p, lambda: None, proc_root=str(root),
                    wait=lambda *a, **k: (PID, None, "Affinity closed during startup."))
    assert states(report.findings)["Startup"] == sc.PROBLEM
    assert report.worst == sc.PROBLEM and not report.running
    assert "keep using it" not in sc.summary(report)


def test_a_prefix_reached_through_a_symlink_is_compared_by_its_real_path(tmp_path):
    real = make_prefix(tmp_path)
    alias = tmp_path / "alias"
    alias.symlink_to(real)
    root = fake_proc(tmp_path, real, good_maps(real))      # maps hold real paths
    assert states(sc.evidence(alias, PID, "", str(root)))["vkd3d-proton"] == sc.OK


def test_the_panel_never_shows_another_prefixs_check(tmp_path):
    _qapp()
    from affinity_manager.statepanel import StatePanel
    panel = StatePanel()
    panel.reports = tmp_path / "reports"
    other_name = tmp_path / "Test-2"
    same_name_elsewhere = tmp_path / "elsewhere" / "Test"
    for prefix in (other_name, same_name_elsewhere):
        sc.save(sc.Report(str(prefix), "2026-12-04T18:09:42",
                          findings=[sc.Finding("GPU", sc.PROBLEM, "")]), panel.reports)
    panel._prefix = tmp_path / "Test"
    assert panel.last_start_check() == ""


def test_an_optional_piece_that_is_not_installed_is_no_problem(tmp_path):
    _qapp()
    from PyQt6.QtWidgets import QPushButton

    from affinity_manager.setup import checks
    from affinity_manager.setup.engine import State, Status
    from affinity_manager.statepanel import StatePanel
    by_key = {c.key: c for c in checks.components()}
    panel = StatePanel()
    panel._prefix = tmp_path
    panel._results = [(by_key["loader"], Status(State.OK, "loader 1.1.0")),
                      (by_key["document-title"], Status(State.OFF, "optional"))]
    panel._fill()
    assert panel.summary.text().startswith("1 of 1 OK")
    assert "to update or repair" not in panel.summary.text()
    assert panel.update_all.text() == "Update all" and not panel.update_all.isEnabled()
    holders = [panel.tree.itemWidget(panel.tree.topLevelItem(i), 3)
               for i in range(panel.tree.topLevelItemCount())]
    assert [b.text() for h in holders if h is not None
            for b in h.findChildren(QPushButton)] == ["Install"]


def test_only_the_newest_results_of_a_prefix_are_kept(tmp_path):
    folder = tmp_path / "startchecks"
    mine = tmp_path / "a" / "Test"
    other = tmp_path / "b" / "Test"          # same folder name, another place
    mine.mkdir(parents=True)
    other.mkdir(parents=True)
    sc.save(sc.Report(str(other), "2026-12-01T09:00:00"), folder, keep=2)
    for day in range(1, 6):
        sc.save(sc.Report(str(mine), f"2026-12-0{day}T10:00:00"), folder, keep=2)
    assert [d["started"] for _f, d in sc.saved(mine, folder)] == [
        "2026-12-04T10:00:00", "2026-12-05T10:00:00"]
    assert len(sc.saved(other, folder)) == 1


def test_vulkan_is_judged_by_the_gpu_held_not_the_first_driver_mapped(tmp_path):
    """R36: the Vulkan loader maps every installed driver, so an AMD machine
    read "Intel" and a lavapipe fallback read OK."""
    p = make_prefix(tmp_path)
    every = [m for m in good_maps(p) if "vulkan" not in m] + [
        "/usr/lib/libvulkan_intel.so", "/usr/lib/libvulkan_intel_hasvk.so",
        "/usr/lib/libvulkan_lvp.so", "/usr/lib/libvulkan_radeon.so"]
    (tmp_path / "amd").mkdir()
    (tmp_path / "cpu").mkdir()
    amd = fake_proc(tmp_path / "amd", p, every, drm=("amdgpu",))
    found = {f.what: f for f in sc.evidence(p, PID, "", str(amd))}
    assert found["Vulkan"].state == sc.OK and found["Vulkan"].detail == \
        "Vulkan runs on the AMD (RADV) driver."
    cpu = fake_proc(tmp_path / "cpu", p, every, drm=())
    assert states(sc.evidence(p, PID, "", str(cpu)))["Vulkan"] == sc.PROBLEM


def test_running_with_no_window_is_a_problem_that_offers_a_fresh_profile(tmp_path):
    """O10: Affinity up but showing no window. Said, and the window then
    offers a fresh profile; nothing is moved by the check itself."""
    p = make_prefix(tmp_path)
    root = tmp_path / "proc"
    root.mkdir()
    profile = p / "drive_c/users/me/AppData/Roaming/Affinity/Affinity/3.0"
    (profile / "Settings.xml").write_text("mine")

    def launch():                     # Affinity appears once started
        fake_proc(tmp_path, p, good_maps(p))

    def wait(*_a, **_k):
        return PID, 12.0, "Affinity is up."

    report = sc.run(p, launch, proc_root=str(root), wait=wait, has_window=lambda pid: False)
    assert report.no_window
    assert states(report.findings)["Window"] == sc.PROBLEM
    assert (profile / "Settings.xml").read_text() == "mine"
    for answer, flagged in ((True, False), (None, False)):
        import shutil
        shutil.rmtree(root / str(PID))
        r = sc.run(p, launch, proc_root=str(root), wait=wait,
                   has_window=lambda pid, a=answer: a)
        assert r.no_window is flagged and "Window" not in states(r.findings)


def test_a_fresh_profile_keeps_the_old_one_beside_it(tmp_path):
    from affinity_manager import freshprofile
    p = make_prefix(tmp_path)
    profile = p / "drive_c/users/me/AppData/Roaming/Affinity/Affinity/3.0"
    (profile / "Settings.xml").write_text("mine")
    t = time.struct_time((2026, 12, 15, 10, 30, 0, 1, 349, -1))
    kept = freshprofile.set_aside(p, now=lambda: t)
    assert kept.name == "3.0.kept-20261215-103000"
    assert (kept / "Settings.xml").read_text() == "mine"
    assert profile.is_dir() and not any(profile.iterdir())
    again = freshprofile.set_aside(p, now=lambda: t)       # same second: a second name
    assert again != kept and again.exists() and kept.exists()


def test_the_window_offers_the_fresh_profile_and_acts_only_on_yes(tmp_path, monkeypatch):
    _qapp()
    import AffinityLinuxManager as app
    from affinity_manager import freshprofile, liveness, prefixlog
    calls = []
    monkeypatch.setattr(liveness, "end_leftovers", lambda path, **k: calls.append(("end", k)))
    monkeypatch.setattr(freshprofile, "set_aside", lambda path: calls.append("aside") or path / "kept")
    monkeypatch.setattr(prefixlog, "write", lambda *a: None)
    win = type("W", (), {"status": type("S", (), {"setText": lambda self, t: None})(),
                         "start_and_check": lambda self: calls.append("again")})()
    for answer, want in ((app.QMessageBox.StandardButton.No, []),
                         (app.QMessageBox.StandardButton.Yes,
                          [("end", {"include_affinity": True}), "aside", "again"])):
        calls.clear()
        monkeypatch.setattr(app.QMessageBox, "question", lambda *a, ans=answer, **k: ans)
        app.ManagerWindow._offer_fresh_profile(win, "Work", tmp_path)  # ty: ignore[invalid-argument-type]
        assert calls == want
