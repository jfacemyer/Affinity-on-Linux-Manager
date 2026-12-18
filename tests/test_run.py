"""affinity-on-linux-manager.py: the single file that starts the manager straight from the repository.

Never touches the network. Each test builds a tarball shaped like a git forge's --
one top directory, the commit in the pax header -- and hands it to the launcher in
place of the download.
"""
import importlib.util
import io
import os
import sys
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("bootstrap", ROOT / "affinity-on-linux-manager.py")
run = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run)

COMMIT_A = "a" * 40
COMMIT_B = "b" * 40


def tarball(commit=COMMIT_A, extra=None, missing=(), top="affinity-on-linux-manager"):
    files = {
        "AffinityLinuxManager.py": b"# the manager\n",
        "affinity_manager/__init__.py": b"",
        "affinity-on-linux-manager.py": b"# the launcher\n",
    }
    for name in missing:
        files.pop(name)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", format=tarfile.PAX_FORMAT,
                      pax_headers={"comment": commit} if commit else {}) as tf:
        root = tarfile.TarInfo(top)
        root.type = tarfile.DIRTYPE
        tf.addfile(root)
        for name, data in files.items():
            info = tarfile.TarInfo(f"{top}/{name}")
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
        for info, data in (extra or []):
            tf.addfile(info, io.BytesIO(data) if data is not None else None)
    return buf.getvalue()


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    for name in ("AFFINITY_MANAGER_REPO", "AFFINITY_MANAGER_BRANCH",
                 "AFFINITY_MANAGER_SOURCE", "AFFINITY_MANAGER_RELEASE",
                 "AFFINITY_MANAGER_SELF_REPO", "AFFINITY_MANAGER_LAUNCHER",
                 "AFFINITY_MANAGER_FETCH_FAILED"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(run, "check_environment", lambda: None)
    monkeypatch.setattr(run, "ensure_pyqt", lambda: None)
    monkeypatch.setattr(run, "in_use", lambda path: False)
    calls = []
    served = {"data": tarball(), "tag": "v1.0.0"}

    def download(url):
        calls.append(url)
        if isinstance(served["data"], Exception):
            raise served["data"]
        return served["data"]

    def latest(repo_url, timeout=30):
        calls.append(f"latest:{repo_url}")
        if isinstance(served["tag"], Exception):
            raise served["tag"]
        return served["tag"]

    monkeypatch.setattr(run, "download", download)
    monkeypatch.setattr(run, "latest_release", latest)
    started = []
    return type("Env", (), {
        "root": run.cache_root(None), "calls": calls, "served": served,
        "started": started, "tmp": tmp_path,
        "go": staticmethod(lambda *args: run.main(list(args),
                                                  run=lambda exe, cmd: started.append(cmd))),
    })()


def copy_of(command):
    return Path(command[1]).parent


def test_it_downloads_the_latest_release_and_starts_it(env):
    assert env.go("--some-flag") == 0
    assert env.calls == [f"latest:{run.REPO}", f"{run.REPO}/archive/v1.0.0.tar.gz"]
    command = env.started[0]
    assert command[0] == sys.executable
    assert Path(command[1]).name == "AffinityLinuxManager.py"
    assert copy_of(command).name == "v1.0.0"
    assert command[2:] == ["--some-flag"]
    assert os.environ["AFFINITY_MANAGER_RELEASE"] == "v1.0.0"


def test_a_release_already_here_is_not_downloaded_again(env):
    env.go()
    env.go()
    assert env.calls.count(f"{run.REPO}/archive/v1.0.0.tar.gz") == 1
    assert copy_of(env.started[1]) == copy_of(env.started[0])


def test_a_new_release_gets_its_own_copy(env):
    env.go()
    env.served["tag"] = "v1.1.0"
    env.go()
    assert copy_of(env.started[1]).name == "v1.1.0"
    assert [p.name for p in run.copies(env.root)] == ["v1.1.0", "v1.0.0"]


def test_the_newest_release_wins_by_version_not_by_date(env):
    env.served["tag"] = "v1.10.0"
    env.go()
    env.served["tag"] = "v1.9.0"
    env.go()                                    # unpacked later, but older
    assert run.copies(env.root)[0].name == "v1.10.0"


def test_cached_starts_without_touching_the_network(env):
    env.go()
    env.calls.clear()
    assert env.go("--cached", "--x") == 0
    assert env.calls == []
    assert copy_of(env.started[1]).name == "v1.0.0"
    assert env.started[1][2:] == ["--x"]


def test_cached_with_nothing_cached_downloads(env):
    assert env.go("--cached") == 0
    assert copy_of(env.started[0]).name == "v1.0.0"


def test_offline_starts_the_newest_copy_it_has(env):
    env.go()
    env.served["tag"] = OSError("Network is unreachable")
    assert env.go() == 0
    assert copy_of(env.started[1]) == copy_of(env.started[0])


def test_offline_with_nothing_cached_refuses_and_says_why(env, capsys):
    env.served["tag"] = OSError("Network is unreachable")
    assert env.go() == 1
    assert env.started == []
    assert "no earlier copy" in capsys.readouterr().err


def test_the_launcher_is_kept_outside_the_cache(env):
    env.go()
    kept = env.tmp / "data" / "AffinityOnLinux" / "manager" / "affinity-on-linux-manager.py"
    assert kept.read_bytes() == b"# the launcher\n"
    assert os.environ["AFFINITY_MANAGER_LAUNCHER"] == str(kept)


def test_a_tarball_without_the_manager_is_refused(env, capsys):
    env.served["data"] = tarball(missing=["AffinityLinuxManager.py"])
    assert env.go() == 1
    assert env.started == [] and run.copies(env.root) == []
    assert "Affinity on Linux Manager" in capsys.readouterr().err


def test_an_interrupted_unpack_is_never_started(env, monkeypatch):
    """Built under a temporary name and renamed into place; a half-unpacked
    copy must not be the one the next offline run picks."""
    real_extract = tarfile.TarFile.extract
    count = {"n": 0}

    def flaky(self, member, path="", **kw):
        count["n"] += 1
        if count["n"] == 2:
            raise OSError(28, "No space left on device")
        return real_extract(self, member, path, **kw)

    monkeypatch.setattr(tarfile.TarFile, "extract", flaky)
    with pytest.raises(OSError):
        env.go()
    assert run.copies(env.root) == []
    assert not [p for p in env.root.iterdir() if ".partial-" in p.name]


@pytest.mark.parametrize("name", ["affinity-on-linux-manager/../../escape.py",
                                  "/etc/passwd"])
def test_a_path_escaping_the_cache_is_refused(env, name):
    info = tarfile.TarInfo(name)
    info.size = 1
    env.served["data"] = tarball(extra=[(info, b"x")])
    assert env.go() == 1
    assert not (env.root.parent / "escape.py").exists()
    assert run.copies(env.root) == []


def test_a_link_in_the_tarball_is_refused(env):
    """The repository holds no links, so a tarball with one is not it."""
    info = tarfile.TarInfo("affinity-on-linux-manager/evil")
    info.type = tarfile.SYMTYPE
    info.linkname = "/home"
    env.served["data"] = tarball(extra=[(info, None)])
    assert env.go() == 1 and env.started == []


def test_old_copies_are_pruned_but_never_one_in_use(env, monkeypatch):
    env.root.mkdir(parents=True)
    for i in range(5):
        run.extract(tarball(), env.root / f"v1.{i}.0")
    oldest = run.copies(env.root)[-1]
    monkeypatch.setattr(run, "in_use", lambda path: path == oldest)
    run.prune(env.root)
    left = run.copies(env.root)
    assert oldest in left, "a copy a manager is running from was deleted"
    assert len(left) == run.KEEP + 1


def test_a_branch_runs_its_head_in_its_own_cache(env, monkeypatch):
    monkeypatch.setenv("AFFINITY_MANAGER_REPO", "https://example.org/me/Manager/")
    monkeypatch.setenv("AFFINITY_MANAGER_BRANCH", "feature/x")
    env.go()
    assert env.calls == ["https://example.org/me/Manager/archive/feature/x.tar.gz"]
    assert copy_of(env.started[0]).name == COMMIT_A[:12]
    assert run.cache_root("feature/x").name == "feature-x"
    assert os.environ["AFFINITY_MANAGER_SOURCE"] == f"feature/x @ {COMMIT_A[:12]}"
    assert "AFFINITY_MANAGER_RELEASE" not in os.environ


def test_without_a_commit_in_the_header_the_contents_name_the_copy(env, monkeypatch):
    monkeypatch.setenv("AFFINITY_MANAGER_BRANCH", "dev")
    env.served["data"] = tarball(commit=None)
    env.go()
    assert copy_of(env.started[0]).name.startswith("sha256-")


def test_the_manager_source_is_handed_on_under_its_own_name(env, monkeypatch):
    """The manager's source goes on under a name of its own, and the
    originals go, so a restart from inside cannot start the branch again."""
    monkeypatch.setenv("AFFINITY_MANAGER_REPO", "https://git.example.org/o/r")
    monkeypatch.setenv("AFFINITY_MANAGER_BRANCH", "staging")
    env.go()
    assert os.environ["AFFINITY_MANAGER_SELF_REPO"] == "https://git.example.org/o/r"
    assert "AFFINITY_MANAGER_REPO" not in os.environ
    assert "AFFINITY_MANAGER_BRANCH" not in os.environ


def test_a_missing_pyqt6_stops_before_downloading(env, monkeypatch, capsys):
    def no_qt():
        raise run.Refused(run.PYQT_HINT)

    monkeypatch.setattr(run, "check_environment", no_qt)
    assert env.go() == 1
    assert env.calls == [] and "pacman" in capsys.readouterr().err


@pytest.mark.parametrize("tag,version", [
    ("v1.3.0", (1, 3, 0, run.FINAL)), ("2.0.10", (2, 0, 10, run.FINAL)),
    ("v1.3", (1, 3, 0, run.FINAL)), ("v1.0-rc1", (1, 0, 0, 1)),
    ("v1.0.0-rc2", (1, 0, 0, 2)), ("nightly", None), ("v1.0-beta", None)])
def test_release_tags_are_versions(tag, version):
    assert run.version_of(tag) == version


def test_a_release_candidate_comes_before_its_release():
    tags = ["v1.0", "v1.0-rc2", "v0.2.0", "v1.0-rc1", "v1.0.1"]
    assert sorted(tags, key=run.version_of) == \
        ["v0.2.0", "v1.0-rc1", "v1.0-rc2", "v1.0", "v1.0.1"]


def test_release_api_urls_are_spelled_for_the_service():
    assert run.latest_release_url("https://github.com/o/r") == \
        "https://api.github.com/repos/o/r/releases/latest"
    assert run.latest_release_url("https://git.example.org/o/r") == \
        "https://git.example.org/api/v1/repos/o/r/releases/latest"
    assert run.latest_release_url("http://127.0.0.1:8080/o/r") == \
        "http://127.0.0.1:8080/api/v1/repos/o/r/releases/latest"


def test_the_docstring_and_readme_give_the_command_the_code_uses():
    """The curl line is what people copy; it must name this file on main, and
    -f, so a failed download stops curl instead of feeding a 404 page to python3."""
    url = f"{run.REPO}/raw/main/affinity-on-linux-manager.py"
    assert f"curl -fsSL {url} | python3" in run.__doc__
    assert f"curl -fsSL {url} | python3" in (ROOT / "README.md").read_text()


def test_piped_from_the_url_it_says_so(env, monkeypatch):
    monkeypatch.setattr(run, "from_url", lambda: True)
    env.go()
    assert os.environ["AFFINITY_MANAGER_FROM_URL"] == "1"
    monkeypatch.setattr(run, "from_url", lambda: False)
    env.go("--cached")
    assert "AFFINITY_MANAGER_FROM_URL" not in os.environ


def test_run_from_its_file_it_is_not_from_the_url():
    assert not run.from_url()


@pytest.mark.parametrize("failure", [
    "incomplete", "portal", "truncated",
])
def test_a_failed_update_starts_the_copy_it_has_and_says_why(env, failure):
    # R39: only OSError fell back; these gave a traceback. The manager is told
    # (AFFINITY_MANAGER_FETCH_FAILED) so it can say so and offer to try again.
    import http.client
    import json
    env.go()
    assert run.FETCH_FAILED not in os.environ
    env.served["tag"] = "v1.1.0"
    if failure == "incomplete":
        env.served["data"] = http.client.IncompleteRead(b"partial", 100)
    elif failure == "portal":
        env.served["tag"] = json.JSONDecodeError("Expecting value", "<html>", 0)
    else:
        env.served["data"] = tarball()[:200]
    assert env.go() == 0
    assert copy_of(env.started[1]).name == "v1.0.0"
    assert "v1.0.0" in os.environ[run.FETCH_FAILED]
    assert not [p for p in env.root.iterdir() if ".partial-" in p.name]


def test_a_good_start_clears_an_earlier_failure(env, monkeypatch):
    monkeypatch.setenv(run.FETCH_FAILED, "earlier")
    env.go()
    assert run.FETCH_FAILED not in os.environ


def test_cached_starts_latest_not_a_withdrawn_higher_release(env):
    # R40: v1.1.0 was withdrawn; latest is v1.0.0 again.
    env.served["tag"] = "v1.1.0"
    env.go()
    env.served["tag"] = "v1.0.0"
    env.go()
    assert copy_of(env.started[1]).name == "v1.0.0"
    env.go("--cached")
    assert copy_of(env.started[2]).name == "v1.0.0"
    env.served["tag"] = OSError("offline")
    env.go()
    assert copy_of(env.started[3]).name == "v1.0.0"
