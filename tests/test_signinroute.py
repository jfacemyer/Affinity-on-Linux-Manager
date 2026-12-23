"""The sign-in router: where an affinity:// link goes.

Run against a made-up /proc, so the machine's own processes (an Affinity the
user is working in) never decide a result, and with notifications captured.
"""
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from affinity_manager import defaultentry, signinroute

EXCHANGE = "feec31da-0f25-41aa-a515-68b35e404ae8"
LINK = "affinity://canva/authorize?code=" + "x" * 40 + "&exchangeId=" + EXCHANGE
TICKS = 100


def fake_proc(root: Path, procs: list[tuple[int, str, str, int]]) -> Path:
    """procs: (pid, comm, WINEPREFIX, seconds after boot it started)."""
    proc = root / "proc"
    proc.mkdir()
    (proc / "stat").write_text("cpu 0 0 0 0\nbtime 1000\n")
    for pid, comm, prefix, started in procs:
        d = proc / str(pid)
        d.mkdir()
        (d / "comm").write_text(comm + "\n")
        (d / "environ").write_bytes(b"HOME=/h\0WINEPREFIX=" + prefix.encode() + b"\0")
        fields = ["S"] + ["0"] * 18 + [str(started * TICKS)] + ["0"] * 10
        (d / "stat").write_text(f"{pid} ({comm}) " + " ".join(fields) + "\n")
    return proc


def route(root: Path, name: str, sign_in=True, facades=True) -> dict:
    path = root / name
    path.mkdir(exist_ok=True)
    if facades:
        (path / signinroute.FACADE).parent.mkdir(parents=True)
        (path / signinroute.FACADE).write_bytes(b"MZ")
    return {"name": name, "path": str(path), "argv": ["wine", f"{name}.exe"],
            "env": {"WINEPREFIX": str(path)}, "sign_in": sign_in}


def test_the_link_goes_to_the_prefix_where_affinity_is_running_not_the_default(tmp_path):
    work, trial = route(tmp_path, "Work"), route(tmp_path, "Trial")
    proc = fake_proc(tmp_path, [(10, "Affinity.exe", trial["path"], 50),
                                (11, "wineserver", work["path"], 40)])
    chosen, why = signinroute.choose({"default": work["path"], "prefixes": [work, trial]},
                                     signinroute.running_affinity(proc))
    assert chosen is trial and "running there" in why


def test_with_affinity_in_two_prefixes_the_one_started_last_gets_it(tmp_path):
    work, trial = route(tmp_path, "Work"), route(tmp_path, "Trial")
    proc = fake_proc(tmp_path, [(10, "Affinity.exe", work["path"], 50),
                                (20, "Affinity.exe", trial["path"], 90)])
    chosen, why = signinroute.choose({"default": None, "prefixes": [work, trial]},
                                     signinroute.running_affinity(proc))
    assert chosen is trial and "started last" in why


def test_a_prefix_whose_wine_cannot_take_it_is_never_handed_the_link(tmp_path):
    old = route(tmp_path, "Old", sign_in=False)
    work = route(tmp_path, "Work")
    proc = fake_proc(tmp_path, [(10, "Affinity.exe", old["path"], 50)])
    chosen, why = signinroute.choose({"default": work["path"], "prefixes": [old, work]},
                                     signinroute.running_affinity(proc))
    assert chosen is None and "Old" in why and "cannot take" in why


def test_affinity_in_a_prefix_the_manager_does_not_know_is_not_guessed_at(tmp_path):
    work = route(tmp_path, "Work")
    stranger = tmp_path / "elsewhere"
    stranger.mkdir()
    proc = fake_proc(tmp_path, [(10, "Affinity.exe", str(stranger), 50)])
    chosen, why = signinroute.choose({"default": work["path"], "prefixes": [work]},
                                     signinroute.running_affinity(proc))
    assert chosen is None and "Find prefixes" in why


def test_with_affinity_running_nowhere_nothing_is_started_even_with_a_default(tmp_path):
    # A new Affinity would drop the link: it has no sign-in waiting.
    work, trial = route(tmp_path, "Work"), route(tmp_path, "Trial")
    chosen, why = signinroute.choose({"default": work["path"], "prefixes": [work, trial]},
                                     signinroute.running_affinity(fake_proc(tmp_path, [])), LINK)
    assert chosen is None and "not running" in why and "sign in again" in why


def waiting(prefix: dict, *ids: str, user="affinityonlinux") -> None:
    marker = Path(prefix["path"]) / signinroute.PENDING.replace("*", user)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text("".join(i + "\n" for i in ids))


def test_the_affinity_that_recorded_this_sign_in_gets_it_though_it_started_first(tmp_path):
    work, trial = route(tmp_path, "Work"), route(tmp_path, "Trial")
    waiting(work, EXCHANGE.upper())
    waiting(trial, "00000000-1111-2222-3333-444444444444")
    proc = fake_proc(tmp_path, [(10, "Affinity.exe", work["path"], 50),
                                (20, "Affinity.exe", trial["path"], 90)])
    chosen, why = signinroute.choose({"default": None, "prefixes": [work, trial]},
                                     signinroute.running_affinity(proc), LINK)
    assert chosen is work and "asked" in why


def test_an_affinity_waiting_for_another_sign_in_is_never_guessed(tmp_path):
    # Trial says it waits for something else; Work's loader says nothing.
    work, trial = route(tmp_path, "Work"), route(tmp_path, "Trial")
    waiting(trial, "00000000-1111-2222-3333-444444444444")
    proc = fake_proc(tmp_path, [(10, "Affinity.exe", work["path"], 50),
                                (20, "Affinity.exe", trial["path"], 90)])
    chosen, _ = signinroute.choose({"default": None, "prefixes": [work, trial]},
                                   signinroute.running_affinity(proc), LINK)
    assert chosen is work


def test_a_link_no_running_affinity_waits_for_is_not_handed(tmp_path):
    trial = route(tmp_path, "Trial")
    waiting(trial, "00000000-1111-2222-3333-444444444444")
    proc = fake_proc(tmp_path, [(20, "Affinity.exe", trial["path"], 90)])
    chosen, why = signinroute.choose({"default": None, "prefixes": [trial]},
                                     signinroute.running_affinity(proc), LINK)
    assert chosen is None and "earlier attempt" in why


def test_a_prefix_without_the_winrt_facades_is_not_handed_the_link(tmp_path):
    work = route(tmp_path, "Work", facades=False)
    proc = fake_proc(tmp_path, [(10, "Affinity.exe", work["path"], 50)])
    chosen, why = signinroute.choose({"default": None, "prefixes": [work]},
                                     signinroute.running_affinity(proc), LINK)
    assert chosen is None and "WinRT facades" in why and "Work" in why


def test_the_exchange_id_is_read_from_the_link():
    assert signinroute.exchange_id(LINK) == EXCHANGE
    assert signinroute.exchange_id("affinity://canva/authorize?code=x") is None


def test_with_affinity_running_nowhere_and_no_default_nothing_is_started(tmp_path):
    proc = fake_proc(tmp_path, [])
    chosen, why = signinroute.choose({"default": None, "prefixes": [route(tmp_path, "Work")]},
                                     signinroute.running_affinity(proc))
    assert chosen is None and "not running" in why


def test_main_hands_the_link_and_logs_only_its_length(tmp_path):
    folder = tmp_path / "sign-in"
    folder.mkdir()
    trial = route(tmp_path, "Trial")
    (folder / signinroute.ROUTES).write_text(json.dumps({"default": None, "prefixes": [trial]}))
    proc = fake_proc(tmp_path, [(10, "Affinity.exe", trial["path"], 50)])
    started, told = [], []
    code = signinroute.main([LINK], folder=folder, proc_root=proc,
                            popen=lambda argv, **kw: started.append((argv, kw)), notify=told.append)
    assert code == 0 and not told
    argv, kw = started[0]
    assert argv == ["wine", "Trial.exe", LINK] and kw["env"]["WINEPREFIX"] == trial["path"]
    log = (folder / signinroute.LOG).read_text()
    assert f"{len(LINK)}-character" in log and "code=" not in log


def test_main_says_why_when_it_cannot_hand_the_link(tmp_path):
    folder = tmp_path / "sign-in"
    folder.mkdir()
    told = []
    code = signinroute.main([LINK], folder=folder, proc_root=fake_proc(tmp_path, []),
                            popen=lambda *a, **k: None, notify=told.append)
    assert code == 1 and told and "not running" in told[0]


def test_something_that_is_not_a_sign_in_link_is_ignored(tmp_path):
    folder = tmp_path / "sign-in"
    folder.mkdir()
    started = []
    assert signinroute.main(["https://example.com"], folder=folder,
                            popen=lambda *a, **k: started.append(a), notify=lambda t: None) == 2
    assert not started


def test_the_installed_copy_runs_on_its_own(tmp_path, monkeypatch):
    # The handler runs the copy in the manager's directory with python3 -I:
    # no manager package on the path, liveness found beside it.
    monkeypatch.setattr(defaultentry, "router_dir", lambda: tmp_path / "sign-in")
    router = defaultentry.install_router()
    result = subprocess.run([sys.executable, "-I", str(router), "not-a-link"],
                            capture_output=True, text=True, timeout=60, check=False)
    assert result.returncode == 2, result.stderr
    assert "not a sign-in link" in (tmp_path / "sign-in" / signinroute.LOG).read_text()


# ── installs the manager does not list (pi317, 2026-12-21) ──────────────────


def unlisted(root: Path, name="appimage-prefix", wine_takes=True, launcher=True):
    """An install nobody listed, with Affinity running in it under a Wine
    build of its own: (prefix, /proc, Wine root)."""
    prefix = route(root, name)
    wine = root / "wine-build"
    (wine / "bin").mkdir(parents=True)
    (wine / "bin" / "wine").write_text("#!/bin/sh\n")
    unix = wine / "lib" / "wine" / "x86_64-unix"
    unix.mkdir(parents=True)
    (unix / "wine-preloader").write_text("")
    windows = wine / "lib" / "wine" / "x86_64-windows"
    windows.mkdir(parents=True)
    (windows / "wintypes.dll").write_bytes(
        b"MZ" + ("WinMetadata" if wine_takes else "nothing").encode("utf-16-le"))
    if launcher:
        exe = Path(prefix["path"]) / signinroute.LAUNCHER.replace("*", "Affinity")
        exe.parent.mkdir(parents=True)
        exe.write_bytes(b"MZ")
    proc = fake_proc(root, [(30, "Affinity.exe", prefix["path"], 60)])
    (proc / "30" / "environ").write_bytes(
        b"WINEPREFIX=" + prefix["path"].encode() + b"\0WINEESYNC=1\0SECRET=no\0")
    (proc / "30" / "exe").symlink_to(unix / "wine-preloader")
    return prefix, proc, wine


def run_main(folder: Path, proc: Path):
    started, told = [], []
    code = signinroute.main([LINK], folder=folder, proc_root=proc,
                            popen=lambda argv, **kw: started.append((argv, kw)), notify=told.append)
    return code, started, told


def test_an_unlisted_affinity_that_recorded_this_sign_in_gets_it_through_its_own_wine(tmp_path):
    folder = tmp_path / "sign-in"
    folder.mkdir()
    work = route(tmp_path, "Work")
    (folder / signinroute.ROUTES).write_text(json.dumps({"default": work["path"],
                                                         "prefixes": [work]}))
    prefix, proc, wine = unlisted(tmp_path)
    waiting(prefix, EXCHANGE)
    code, started, told = run_main(folder, proc)
    assert code == 0 and not told
    argv, kw = started[0]
    assert argv[0] == str(wine / "bin" / "wine")
    assert argv[1].endswith("affinity-on-linux.exe") and argv[2] == LINK
    assert kw["env"]["WINEPREFIX"] == prefix["path"] and kw["env"]["WINEESYNC"] == "1"
    assert "SECRET" not in kw["env"]
    assert "asked for this sign-in" in (folder / signinroute.LOG).read_text()


def test_an_unlisted_affinity_that_did_not_record_it_is_not_guessed_at(tmp_path):
    folder = tmp_path / "sign-in"
    folder.mkdir()
    _, proc, _ = unlisted(tmp_path)
    code, started, told = run_main(folder, proc)
    assert code == 1 and not started
    assert "AppImage" in told[0] and "make-default" in told[0]
    assert "did not record this sign-in" in (folder / signinroute.LOG).read_text()


def test_an_unlisted_affinity_whose_wine_cannot_take_it_is_not_handed_it(tmp_path):
    folder = tmp_path / "sign-in"
    folder.mkdir()
    prefix, proc, _ = unlisted(tmp_path, wine_takes=False)
    waiting(prefix, EXCHANGE)
    code, started, _ = run_main(folder, proc)
    assert code == 1 and not started
    assert "cannot take" in (folder / signinroute.LOG).read_text()


def test_an_unlisted_affinity_without_the_launcher_is_not_handed_it(tmp_path):
    # Affinity.exe itself would start a second Affinity, which kills the first.
    folder = tmp_path / "sign-in"
    folder.mkdir()
    prefix, proc, _ = unlisted(tmp_path, launcher=False)
    waiting(prefix, EXCHANGE)
    code, started, _ = run_main(folder, proc)
    assert code == 1 and not started


def test_routes_d_adds_installs_and_routes_json_wins_for_one_both_name(tmp_path):
    folder = tmp_path / "sign-in"
    (folder / signinroute.ROUTES_DIR).mkdir(parents=True)
    work, image = route(tmp_path, "Work"), route(tmp_path, "AppImage")
    (folder / signinroute.ROUTES).write_text(json.dumps({"default": None, "prefixes": [work]}))
    (folder / signinroute.ROUTES_DIR / "a.json").write_text(json.dumps(image))
    (folder / signinroute.ROUTES_DIR / "b.json").write_text(json.dumps(dict(work, name="Other")))
    (folder / signinroute.ROUTES_DIR / "c.json").write_text("not json")
    routes = signinroute.load_routes(folder)
    assert [r["name"] for r in routes["prefixes"]] == ["Work", "AppImage"]
    proc = fake_proc(tmp_path, [(10, "Affinity.exe", image["path"], 50)])
    code, started, _ = run_main(folder, proc)
    assert code == 0 and started[0][0][:2] == ["wine", "AppImage.exe"]


def test_routes_d_works_without_routes_json(tmp_path):
    folder = tmp_path / "sign-in"
    (folder / signinroute.ROUTES_DIR).mkdir(parents=True)
    image = route(tmp_path, "AppImage")
    (folder / signinroute.ROUTES_DIR / "a.json").write_text(json.dumps(image))
    assert signinroute.load_routes(folder)["prefixes"] == [image]
