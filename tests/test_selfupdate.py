"""The manager's own update check: when to offer, and what restarting runs."""
import io
import json
import sys

import pytest

from affinity_manager import selfupdate, settings


@pytest.fixture
def env(tmp_path, monkeypatch):
    store = {}
    monkeypatch.setattr(settings, "get", lambda k, d=None: store.get(k, d))
    monkeypatch.setattr(settings, "set", lambda k, v: store.__setitem__(k, v))
    for name in ("AFFINITY_MANAGER_RELEASE", "AFFINITY_MANAGER_LAUNCHER",
                 "AFFINITY_MANAGER_SELF_REPO"):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


def rel(tag):
    return selfupdate.Release(tag=tag, notes="", url="")


def test_a_newer_release_is_offered(env, monkeypatch):
    monkeypatch.setenv("AFFINITY_MANAGER_RELEASE", "v1.2.0")
    assert selfupdate.worth_offering(rel("v1.10.0"))
    assert not selfupdate.worth_offering(rel("v1.2.0"))
    assert not selfupdate.worth_offering(rel("v1.1.9"))


def test_without_a_release_nothing_is_offered(env):
    """A clone or a branch run has nothing to compare with."""
    assert not selfupdate.worth_offering(rel("v9.0.0"))


def test_a_skipped_release_is_not_offered_but_the_next_one_is(env, monkeypatch):
    monkeypatch.setenv("AFFINITY_MANAGER_RELEASE", "v1.0.0")
    selfupdate.skip(rel("v1.1.0"))
    assert not selfupdate.worth_offering(rel("v1.1.0"))
    assert selfupdate.worth_offering(rel("v1.2.0"))


def test_any_failure_is_silence(env, monkeypatch):
    def offline(*a, **k):
        raise OSError("Network is unreachable")
    monkeypatch.setattr(selfupdate.urllib.request, "urlopen", offline)
    assert selfupdate.fetch_latest() is None

    monkeypatch.setattr(selfupdate.urllib.request, "urlopen",
                        lambda *a, **k: io.BytesIO(b"<html>rate limited</html>"))
    assert selfupdate.fetch_latest() is None


def test_the_latest_release_is_read_with_its_notes(env, monkeypatch):
    body = json.dumps({"tag_name": "v1.3.0", "body": "- faster", "html_url": "u"}).encode()
    seen = {}

    def answer(request, timeout):
        seen["url"], seen["timeout"] = request.full_url, timeout
        return io.BytesIO(body)

    monkeypatch.setattr(selfupdate.urllib.request, "urlopen", answer)
    assert selfupdate.fetch_latest() == selfupdate.Release("v1.3.0", "- faster", "u")
    assert seen["url"] == ("https://api.github.com/repos/jfacemyer/"
                           "Affinity-on-Linux-Manager/releases/latest")
    assert seen["timeout"] == selfupdate.TIMEOUT


def test_restart_runs_the_kept_launcher_without_cached(env, monkeypatch):
    assert selfupdate.restart_command(["--cached"]) is None
    kept = env / "affinity-on-linux-manager.py"
    kept.write_text("# launcher")
    monkeypatch.setenv("AFFINITY_MANAGER_LAUNCHER", str(kept))
    assert selfupdate.restart_command(["--cached", "--x"]) == [sys.executable, str(kept), "--x"]


def test_the_restart_runs_the_latest_release_not_the_installers_branch(env, monkeypatch):
    monkeypatch.setenv("AFFINITY_MANAGER_SELF_REPO", "https://git.example.org/o/manager")
    env_out = selfupdate.restart_env({"AFFINITY_MANAGER_REPO": "https://x/installer",
                                      "AFFINITY_MANAGER_BRANCH": "main", "HOME": "/h"})
    assert env_out == {"AFFINITY_MANAGER_REPO": "https://git.example.org/o/manager",
                       "HOME": "/h"}


def test_release_candidates_are_offered_in_order(monkeypatch):
    monkeypatch.setenv("AFFINITY_MANAGER_RELEASE", "v1.0-rc1")
    assert selfupdate.worth_offering(rel("v1.0-rc2"))
    assert selfupdate.worth_offering(rel("v1.0"))
    assert not selfupdate.worth_offering(rel("v1.0-rc1"))
    monkeypatch.setenv("AFFINITY_MANAGER_RELEASE", "v1.0")
    assert not selfupdate.worth_offering(rel("v1.0-rc2"))
