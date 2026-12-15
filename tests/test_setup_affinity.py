"""Installing Affinity: the kept installers, the setup window, the MSI fallback.

No network and no Wine: the server is a fake ranged fetch, and the Wine
programs are recorded by the fake runner from test_setup_repair, which can
put Affinity.exe in place the way a setup would.
"""
from pathlib import Path

import pytest

from affinity_manager.setup import affinity_setup, checks
from affinity_manager.setup.engine import InstallError, State
from tests import test_setup_repair as repair
from tests.test_setup_repair import FakeWine, state

env = repair.env          # the repair tests' fake prefix, as a fixture here too


def served(data: bytes):
    def ranged(url, start, end):
        return data[start:end + 1], len(data)
    return ranged


def blob(seed: bytes) -> bytes:
    return b"MZ" + seed * (400 * 1024 // len(seed))


def test_a_kept_installer_is_recognized_by_its_ends(tmp_path):
    current, older = blob(b"3.3.3"), blob(b"3.3.1")
    a, b = tmp_path / "a.exe", tmp_path / "b.exe"
    a.write_bytes(older)
    b.write_bytes(current)
    kept = [("3.3.3.5004", b), ("3.3.1.4000", a)]
    assert affinity_setup.kept_current(ranged=served(current), candidates=kept) == ("3.3.3.5004", b)
    assert affinity_setup.kept_current(ranged=served(blob(b"3.4")), candidates=kept) is None


def test_no_answer_from_the_server_means_download(tmp_path):
    def down(url, start, end):
        raise OSError("offline")
    f = tmp_path / "x.exe"
    f.write_bytes(blob(b"x"))
    assert affinity_setup.kept_current(ranged=down, candidates=[("1.0", f)]) is None


@pytest.fixture
def no_affinity(env, tmp_path, monkeypatch):
    exe = env.app / "Affinity.exe"
    exe.unlink()
    own = tmp_path / "Affinity x64.exe"
    own.write_bytes(b"MZ setup")
    env.ctx.options["affinity_installer"] = own
    monkeypatch.setattr(checks.probe, "affinity_version", lambda p: "3.3.3.5004" if exe.exists() else None)
    env.exe, env.own = exe, own
    return env


def test_the_setup_window_installs_it(no_affinity):
    e = no_affinity
    wine = FakeWine()
    wine.effect = None

    def run(argv, **kw):
        wine.argv.append(argv)
        if argv[-1] == str(e.own):
            e.exe.write_bytes(b"MZ")
        return type("R", (), {"returncode": 0})()

    e.ctx.options["run"] = run
    checks.fix(e.ctx, ["affinity"])
    assert state(e, "affinity") is State.OK
    assert any("click Install" in line for line in e.log)
    assert e.own.exists()                       # the user's own file is left alone


def test_declining_the_msi_leaves_a_clear_error(no_affinity):
    e = no_affinity
    e.ctx.options["run"] = FakeWine()
    asked = []
    e.ctx.ask = lambda title, text: asked.append(title) or False
    with pytest.raises(InstallError, match="Known-issues"):
        checks.fix(e.ctx, ["affinity"])
    assert asked == ["Install Affinity from its MSI package?"]


def test_the_msi_is_installed_with_msiexec_when_asked(no_affinity, monkeypatch):
    e = no_affinity
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        if "msiexec" in argv:
            e.exe.write_bytes(b"MZ")
        return type("R", (), {"returncode": 0})()

    def seven_zip(argv, **kw):
        out = Path(next(a for a in argv if a.startswith("-o"))[2:])
        (out / "Affinity.msi").write_bytes(b"msi")
        return type("R", (), {"returncode": 0})()

    monkeypatch.setattr(affinity_setup.shutil, "which", lambda name: "/usr/bin/7z")
    monkeypatch.setattr(affinity_setup.subprocess, "run", seven_zip)
    e.ctx.options["run"] = run
    e.ctx.ask = lambda title, text: True
    checks.fix(e.ctx, ["affinity"])
    msiexec = next(a for a in calls if "msiexec" in a)
    assert msiexec[3].startswith("Z:\\") and msiexec[3].endswith("Affinity.msi")
    assert "REBOOT=ReallySuppress" in msiexec
    assert not list(e.prefix.glob(".affinity-msi-*"))       # the 640 MB copy is gone
    assert state(e, "affinity") is State.OK


def test_a_downloaded_installer_is_kept_under_the_version_it_installed(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    d = affinity_setup.kept_dir()
    d.mkdir(parents=True)
    f = d / ".current-download.exe"
    f.write_bytes(b"MZ")
    affinity_setup.keep(f, "3.3.3.5004")
    assert [v for v, _ in affinity_setup.kept()] == ["3.3.3.5004"] and not f.exists()


def test_an_affinity_whose_version_cannot_be_read_is_broken(env, monkeypatch):
    """R20, decision 9: the row checks the version, not only that the file is there."""
    monkeypatch.setattr(checks.probe, "affinity_version", lambda p: None)
    assert state(env, "affinity") is State.BROKEN


def test_a_kept_installer_must_leave_its_own_version(no_affinity, tmp_path, monkeypatch):
    e = no_affinity
    monkeypatch.setattr(affinity_setup, "kept_dir", lambda: tmp_path / "kept")
    kept = tmp_path / "kept" / "Affinity-x64-3.3.1.4000.exe"
    kept.parent.mkdir()
    kept.write_bytes(b"MZ setup")
    e.ctx.options["affinity_installer"] = kept

    def setup(argv, **kw):
        e.exe.write_bytes(b"MZ")                    # installs 3.3.3.5004 (the probe says)
        return type("R", (), {"returncode": 0})()
    e.ctx.options["run"] = setup
    with pytest.raises(InstallError, match="installer for Affinity 3.3.1.4000 left Affinity 3.3.3.5004"):
        checks.fix(e.ctx, ["affinity"])
    assert affinity_setup.kept_version(kept) == "3.3.1.4000"
    assert affinity_setup.kept_version(tmp_path / "Affinity x64.exe") is None


def test_a_failed_download_gives_the_address_and_the_own_file_option(tmp_path, monkeypatch):
    """R31: the old installer gave the manual URL and pointed at the own-installer option."""
    def offline(req, timeout):
        raise OSError("Name or service not known")
    monkeypatch.setattr(affinity_setup.urllib.request, "urlopen", offline)
    with pytest.raises(InstallError) as caught:
        affinity_setup.download(affinity_setup.DOWNLOAD_URL, tmp_path / "a.exe")
    text = str(caught.value)
    assert text.startswith("Could not download Affinity: Name or service not known")
    assert affinity_setup.DOWNLOAD_URL in text and "An installer file of your own" in text
