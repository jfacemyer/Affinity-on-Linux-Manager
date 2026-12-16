"""A stuck Wine run told from a slow one, and stopped so its retry can run.

Modelled on 2026-12-11: the Visual C++ setup (vc_redist.x86.exe) waited with
no CPU for minutes, one second after it started, while .NET's background
compiler (mscorsvw.exe) kept a core busy beside it. Stopped and run again,
it was done in seconds.
"""
import os
import pathlib
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from affinity_manager.setup import stallwatch, winerun
from affinity_manager.setup.engine import Context

TICKS = os.sysconf("SC_CLK_TCK")


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_a_run_doing_nothing_is_warned_about_halfway_then_called_stuck():
    clock = Clock()
    watch = stallwatch.Watch(300, now=clock)
    quiet = stallwatch.Sample(cpu=0.24, newest=50.0)
    assert watch.update(quiet) is None
    verdicts = []
    for _ in range(31):
        clock.t += 10
        verdicts.append(watch.update(quiet))
    assert verdicts.count(stallwatch.WARN) == 1
    assert verdicts.index(stallwatch.WARN) == 14          # at 150 s
    assert verdicts[-1] == stallwatch.STALLED              # at 310 s


def test_cpu_or_a_written_file_is_activity_but_a_trickle_of_cpu_is_not():
    clock = Clock()
    watch = stallwatch.Watch(300, now=clock)
    watch.update(stallwatch.Sample(cpu=10.0, newest=50.0))
    clock.t += 200
    assert watch.update(stallwatch.Sample(cpu=10.5, newest=50.0)) is stallwatch.WARN
    clock.t += 50
    assert watch.update(stallwatch.Sample(cpu=11.2, newest=50.0)) is None   # 1.2 s since
    clock.t += 290
    assert watch.update(stallwatch.Sample(cpu=11.2, newest=51.0)) is None   # a file changed
    clock.t += 299
    assert watch.update(stallwatch.Sample(cpu=11.2, newest=51.0)) is stallwatch.WARN
    clock.t += 1
    assert watch.update(stallwatch.Sample(cpu=11.2, newest=51.0)) is stallwatch.STALLED


def test_the_limit_can_be_raised_as_in_the_old_installer(monkeypatch):
    monkeypatch.setenv("AFFINITY_STALL_TIMEOUT", "1800")
    assert stallwatch.Watch().limit == 1800
    monkeypatch.setenv("AFFINITY_STALL_TIMEOUT", "soon")
    assert stallwatch.Watch().limit == stallwatch.STALL_LIMIT


@pytest.fixture
def proc(tmp_path):
    root = tmp_path / "proc"
    root.mkdir()
    (root / "stat").write_text("cpu 1 2 3\nbtime 1700000000\n")
    prefix = tmp_path / "prefix"
    (prefix / "drive_c/windows/temp").mkdir(parents=True)
    (prefix / "drive_c/windows/assembly").mkdir(parents=True)
    (prefix / "drive_c/users/someone/AppData/Local/Temp").mkdir(parents=True)
    pids = iter(range(1000, 2000))

    def spawn(comm, cmdline, cpu_seconds):
        pid = next(pids)
        d = root / str(pid)
        (d / "task" / str(pid)).mkdir(parents=True)
        (d / "environ").write_bytes(b"WINEPREFIX=" + str(prefix).encode() + b"\0")
        (d / "comm").write_text(comm + "\n")
        (d / "cmdline").write_bytes(cmdline.encode() + b"\0/q\0")
        ticks = int(cpu_seconds * TICKS)
        stat = f"{pid} ({comm}) S 1 " + " ".join(["0"] * 9) + f" {ticks} 0 " \
            + " ".join(["0"] * 6) + f" {60 * TICKS} 0 0\n"
        (d / "stat").write_text(stat)
        (d / "task" / str(pid) / "stat").write_text(stat)
        (d / "task" / str(pid) / "wchan").write_text("ntsync_schedule.isra.0")
        return pid
    return type("P", (), {"root": str(root), "prefix": prefix, "spawn": staticmethod(spawn)})()


def test_the_compiler_and_wines_services_are_not_the_steps_work(proc):
    proc.spawn("vc_redist.x86.e", r"Y:\vcrun2022\vc_redist.x86.exe", 0.24)
    proc.spawn("mscorsvw.exe", r"C:\windows\Microsoft.NET\Framework64\v4.0.30319\mscorsvw.exe", 400)
    proc.spawn("services.exe", r"C:\windows\system32\services.exe", 3)
    proc.spawn("bash", "bash", 0.5)
    s = stallwatch.sample(proc.prefix, proc_root=proc.root)
    assert s.cpu == pytest.approx(0.74, abs=0.02)
    assert s.programs == ("vc_redist.x86.exe",)
    net = stallwatch.sample(proc.prefix, count_compiler=True, proc_root=proc.root)
    assert net.cpu == pytest.approx(400.74, abs=0.02)


def test_the_compilers_writes_count_only_for_the_dotnet_steps(proc):
    before = stallwatch.sample(proc.prefix, proc_root=proc.root).newest
    time.sleep(0.02)
    (proc.prefix / "drive_c/windows/assembly/NativeImages_v4.0.30319_64").mkdir()
    assert stallwatch.sample(proc.prefix, proc_root=proc.root).newest == before
    assert stallwatch.sample(proc.prefix, count_compiler=True, proc_root=proc.root).newest > before
    time.sleep(0.02)
    (proc.prefix / "drive_c/users/someone/AppData/Local/Temp/dd_vcredist_x86.log").write_text("x")
    assert stallwatch.sample(proc.prefix, proc_root=proc.root).newest > before


def test_the_snapshot_says_what_each_program_waits_on(proc):
    proc.spawn("vc_redist.x86.e", r"Y:\vcrun2022\vc_redist.x86.exe", 0.24)
    lines = stallwatch.snapshot(proc.prefix, proc_root=proc.root)
    assert len(lines) == 1 and "vc_redist.x86.exe /q" in lines[0]
    assert "S:ntsync_schedule.isra.0 x1" in lines[0] and "CPU 0.2 s" in lines[0]


def test_the_snapshot_names_the_call_and_what_it_waits_on(proc):
    """I1: an X or input-method wait must be told from a Wine lock without
    stopping the program. The X display's socket is named through
    /proc/net/unix, ntsync's device through the fd link."""
    import os
    pid = proc.spawn("vc_redist.x86.e", r"Y:\vcrun2022\vc_redist.x86.exe", 0.1)
    base = Path(proc.root, str(pid))
    for tid, call in ((pid + 1000, "0 0x5 0x7ffd 0x1 0 0 0x7ffd 0x7f"),
                      (pid + 1001, "16 0x9 0x40084e0d 0x7ffd 0 0 0 0x7ffd 0x7f"),
                      (pid + 1002, "202 0x7f00 0x80 0 0 0 0 0x7ffd 0x7f"),
                      (pid + 1003, "-1 0x7ffd 0x7f")):
        task = base / "task" / str(tid)
        task.mkdir()
        (task / "stat").write_text((base / "stat").read_text())
        (task / "wchan").write_text("x")
        (task / "syscall").write_text(call + "\n")
    (base / "fd").mkdir()
    os.symlink("socket:[4242]", base / "fd" / "5")
    os.symlink("/dev/ntsync", base / "fd" / "9")
    (Path(proc.root) / "net").mkdir(exist_ok=True)
    (Path(proc.root) / "net" / "unix").write_text(
        "Num RefCount Protocol Flags Type St Inode Path\n"
        "0000: 00000003 00000000 00000000 0001 03 4242 /tmp/.X11-unix/X0\n")
    line = stallwatch.snapshot(proc.prefix, proc_root=proc.root)[0]
    assert "S:x:read(.X11-unix/X0) x1" in line
    assert "S:x:ioctl(dev/ntsync) x1" in line
    assert "S:x:futex x1" in line and "S:x:user x1" in line
    # the main thread has no syscall file to read: state and wchan alone
    assert "S:ntsync_schedule.isra.0 x1" in line


def test_setup_runs_have_no_input_method_but_windows_people_type_in_keep_it(tmp_path):
    """I1: every Wine thread's XOpenIM handshake with fcitx5 or ibus is where
    the one vc_redist hang stopped; installers need no input method."""
    from affinity_manager.setup import winerun
    assert winerun.env(tmp_path, tmp_path, unattended=True)["XMODIFIERS"] == "@im=none"
    assert winerun.env(tmp_path, tmp_path).get("XMODIFIERS") != "@im=none"


def test_a_watched_run_gets_the_unattended_environment(wine, monkeypatch):
    seen = []
    monkeypatch.setattr(winerun, "_watched", lambda ctx, argv, environ, *a: seen.append(environ) or True)
    assert winerun.run(wine.ctx, ["true"]) is True
    assert seen[0]["XMODIFIERS"] == "@im=none"


@pytest.fixture
def wine(tmp_path, monkeypatch):
    prefix = tmp_path / "prefix"
    (prefix / "drive_c").mkdir(parents=True)
    monkeypatch.setattr(winerun, "wine_dir", lambda p: tmp_path / "wine")
    notes, logs, ended = [], [], []
    monkeypatch.setattr(stallwatch, "PROBE_EVERY", 0.05)
    monkeypatch.setattr(stallwatch, "end_step", lambda p, *a, **k: ended.append(p) or [])
    ctx = Context(prefix=prefix, log=logs.append, note=notes.append)
    return type("W", (), {"ctx": ctx, "notes": notes, "logs": logs, "ended": ended,
                          "log": prefix / winerun.LOG_NAME})()


def test_a_stuck_run_is_stopped_logged_and_reported_false(wine, monkeypatch):
    monkeypatch.setattr(stallwatch, "limit", lambda: 0.4)
    monkeypatch.setattr(stallwatch, "sample", lambda *a, **k: stallwatch.Sample(
        0.24, 50.0, ("vc_redist.x86.exe",)))
    monkeypatch.setattr(stallwatch, "snapshot", lambda p: ["  1496596 vc_redist.x86.exe /q"])
    started = time.monotonic()
    assert winerun.run(wine.ctx, ["sleep", "30"], what="winetricks vcrun2022") is False
    assert time.monotonic() - started < 10
    assert wine.ended == [wine.ctx.prefix]
    text = wine.log.read_text()
    assert "stopped as stuck" in text and "1496596 vc_redist.x86.exe /q" in text
    assert any(n.startswith("vc_redist.x86.exe has done nothing") for n in wine.notes)
    assert wine.notes[-1] == ""
    assert any("vc_redist.x86.exe did nothing for" in line for line in wine.logs)


def test_a_run_that_keeps_working_or_finishes_is_left_alone(wine, monkeypatch):
    monkeypatch.setattr(stallwatch, "limit", lambda: 0.3)
    cpu = iter(range(0, 10_000, 2))
    monkeypatch.setattr(stallwatch, "sample",
                        lambda *a, **k: stallwatch.Sample(float(next(cpu)), 50.0))
    assert winerun.run(wine.ctx, ["sh", "-c", "sleep 1; exit 0"]) is True
    assert winerun.run(wine.ctx, ["sh", "-c", "exit 3"]) is False
    assert wine.ended == [] and not wine.notes


def test_a_run_that_only_prints_is_working(wine, monkeypatch):
    # No CPU to speak of and no files in the watched folders, but output
    # going to aolm-wine.log: the help promises that counts.
    monkeypatch.setattr(stallwatch, "limit", lambda: 0.4)
    # One process, so no child coming and going reads as activity.
    script = "import time\nfor i in range(15):\n    print(i, flush=True)\n    time.sleep(0.1)"
    assert winerun.run(wine.ctx, [sys.executable, "-c", script]) is True
    assert wine.ended == [] and not wine.notes


def test_an_error_in_the_watch_still_stops_the_run(wine, monkeypatch):
    # Code review 2026-12-11: the run has a session of its own, so anything
    # escaping the loop (here a /proc read that is not an OSError) left it
    # running, changing the prefix behind the retry.
    def broken(*a, **k):
        raise RuntimeError("the window went away")
    monkeypatch.setattr(stallwatch, "sample", broken)
    started = time.monotonic()
    with pytest.raises(RuntimeError):
        winerun.run(wine.ctx, ["sleep", "30"])
    assert time.monotonic() - started < 10 and wine.ended == [wine.ctx.prefix]


def test_a_name_cut_inside_a_character_does_not_break_the_scan(proc):
    pid = proc.spawn("vc_redist.x86.e", r"Y:\vcrun2022\vc_redist.x86.exe", 0.24)
    (pathlib.Path(proc.root) / str(pid) / "comm").write_bytes("Установка Affi".encode()[:15] + b"\n")
    assert stallwatch.sample(proc.prefix, proc_root=proc.root).programs == ("vc_redist.x86.exe",)


def test_a_run_that_waits_for_the_user_is_not_watched(wine, monkeypatch):
    monkeypatch.setattr(stallwatch, "limit", lambda: 0.1)
    monkeypatch.setattr(stallwatch, "sample", lambda *a, **k: pytest.fail("watched"))
    assert winerun.run(wine.ctx, ["sh", "-c", "sleep 0.5"], watch=False) is True


def test_winetricks_counts_its_download_and_for_dotnet_the_compiler(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(winerun, "stop_unless_affinity", lambda ctx, what: None)
    monkeypatch.setattr(winerun, "run", lambda ctx, argv, **kw: calls.append(kw) or True)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    ctx = Context(prefix=tmp_path / "p")
    (ctx.prefix / "drive_c/windows").mkdir(parents=True)
    winerun.winetricks(ctx, "vcrun2022", tmp_path / "winetricks")
    winerun.winetricks(ctx, "dotnet48", tmp_path / "winetricks")
    assert calls[0]["extra"] == (tmp_path / "cache/winetricks/vcrun2022",)
    assert calls[0]["count_compiler"] is False and calls[1]["count_compiler"] is True


def test_ending_the_step_leaves_wines_services_and_affinity(tmp_path):
    # Real processes, each with the prefix in its environment.
    prefix = tmp_path / "prefix"
    prefix.mkdir()
    environ = dict(os.environ, WINEPREFIX=str(prefix))
    step = subprocess.Popen(["sleep", "60"], env=environ)
    other = subprocess.Popen(["sleep", "60"], env=dict(os.environ))
    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and step.pid not in [
                p.pid for p in stallwatch.liveness.scan(prefix, wine_only=False).procs]:
            time.sleep(0.05)
        assert stallwatch.end_step(prefix, grace=3) == []
        assert step.wait(timeout=5) is not None
        assert other.poll() is None
    finally:
        for p in (step, other):
            if p.poll() is None:
                p.kill()
                p.wait()
