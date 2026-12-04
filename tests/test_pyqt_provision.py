"""PyQt6 provisioning in the launcher: what is offered where, and that only
the pinned wheels are ever unpacked."""
import hashlib
import importlib.util
import io
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location(
    "launcher_pyqt", ROOT / "affinity-on-linux-manager.py")
run = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run)


@pytest.mark.parametrize("release, expected", [
    ({"ID": "manjaro", "ID_LIKE": "arch"}, "pacman"),
    ({"ID": "cachyos", "ID_LIKE": "arch"}, "pacman"),
    ({"ID": "fedora"}, "dnf"),
    ({"ID": "nobara", "ID_LIKE": "rhel centos fedora"}, "dnf"),
    ({"ID": "linuxmint", "ID_LIKE": "ubuntu debian"}, "apt"),
    ({"ID": "debian"}, "apt"),
    ({"ID": "opensuse-tumbleweed", "ID_LIKE": "opensuse suse"}, "zypper"),
    ({"ID": "gentoo"}, None),
    ({"ID": "steamos", "ID_LIKE": "arch"}, None),
    ({"ID": "bazzite", "ID_LIKE": "fedora"}, None),
])
def test_the_package_offered_for_each_distribution(release, expected):
    command = run.package_command(release, ostree=False)
    assert (command[1] if command else None) == expected
    if command:
        assert command[0] == "sudo"


def test_an_ostree_system_is_never_offered_the_package_manager():
    assert run.package_command({"ID": "fedora"}, ostree=True) is None


def test_os_release_is_read_with_its_quotes(tmp_path):
    f = tmp_path / "os-release"
    f.write_text('NAME="Linux Mint"\nID=linuxmint\nID_LIKE="ubuntu debian"\n# x\n')
    assert run.os_release(f) == {"NAME": "Linux Mint", "ID": "linuxmint",
                                 "ID_LIKE": "ubuntu debian"}
    assert run.os_release(tmp_path / "missing") == {}


def test_every_supported_python_has_a_pinned_sip():
    sip = run.PYQT_WHEELS[("PyQt6-sip", "13.13.1")]
    for minor in range(run.MIN_PYTHON[1], 16):
        assert f"cp3{minor}" in sip


def _wheel(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    return buf.getvalue()


@pytest.fixture
def pinned(monkeypatch, tmp_path):
    """Three small stand-in wheels, pinned by their real hashes."""
    blobs = {
        "a.whl": _wheel({"PyQt6/__init__.py": ""}),
        "b.whl": _wheel({"PyQt6/Qt6/lib/x": "x"}),
        "c.whl": _wheel({"PyQt6/sip.py": ""}),
    }
    table = {(n, "1"): {"*": (n, hashlib.sha256(b).hexdigest())} for n, b in blobs.items()}
    monkeypatch.setattr(run, "PYQT_WHEELS", table)
    monkeypatch.setattr(run, "say", lambda m: None)
    return blobs


def test_the_wheels_are_unpacked_only_once_all_check_out(pinned, tmp_path):
    target = tmp_path / "pyqt6"
    run.install_wheels(target, fetch=lambda url: pinned[url], locate=lambda p, v, n: n)
    assert (target / "PyQt6" / "__init__.py").exists()
    assert (target / "PyQt6" / "Qt6" / "lib" / "x").read_text() == "x"
    assert [p.name for p in tmp_path.iterdir()] == ["pyqt6"]     # no partial left


def test_a_wheel_that_is_not_the_pinned_one_is_refused(pinned, tmp_path):
    target = tmp_path / "pyqt6"
    target.mkdir()
    (target / "old").write_text("kept")
    tampered = dict(pinned, **{"b.whl": _wheel({"evil.py": ""})})
    with pytest.raises(run.Refused, match="not the file that was tested"):
        run.install_wheels(target, fetch=lambda url: tampered[url], locate=lambda p, v, n: n)
    assert (target / "old").read_text() == "kept"                 # untouched
    assert [p.name for p in tmp_path.iterdir()] == ["pyqt6"]


def test_a_wheel_reaching_outside_its_folder_is_refused(monkeypatch, tmp_path):
    bad = _wheel({"../../escape.py": ""})
    monkeypatch.setattr(run, "PYQT_WHEELS",
                        {("x", "1"): {"*": ("x.whl", hashlib.sha256(bad).hexdigest())}})
    monkeypatch.setattr(run, "say", lambda m: None)
    with pytest.raises(run.Refused, match="outside its folder"):
        run.install_wheels(tmp_path / "t", fetch=lambda url: bad, locate=lambda p, v, n: n)
    assert not (tmp_path.parent / "escape.py").exists()


class Answers:
    """A terminal that answers the question with `reply`."""
    def __init__(self, reply):
        self.reply, self.out = reply, io.StringIO()

    def write(self, s):
        self.out.write(s)

    def flush(self):
        pass

    def readline(self):
        return self.reply + "\n"

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_the_question_puts_the_package_first_and_shows_the_command():
    tty = Answers("")
    assert run.ask_pyqt(["sudo", "pacman", "-S", "python-pyqt6"], None, tty) == "package"
    text = tty.out.getvalue()
    assert "sudo pacman -S python-pyqt6" in text
    assert text.index("1) Install your distribution") < text.index("2) Download PyQt6")


def test_without_a_package_the_download_is_the_default():
    assert run.ask_pyqt(None, None, Answers("")) == "wheels"
    assert run.ask_pyqt(None, None, Answers("2")) == "quit"
    assert run.ask_pyqt(None, None, Answers("nonsense")) == "quit"


def test_when_neither_is_possible_it_says_why(monkeypatch):
    tty = Answers("")
    assert run.ask_pyqt(None, "PyQt6's wheels need glibc 2.34 or newer.", tty) == "quit"
    assert "glibc 2.34" in tty.out.getvalue()


@pytest.fixture
def no_qt(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(run, "say", lambda m: None)
    monkeypatch.setattr(run, "wheels_possible", lambda: None)
    state = {"installed": False, "fetched": 0}
    monkeypatch.setattr(run, "qt_importable",
                        lambda extra=None: extra is not None and state["installed"])

    def install(target):
        state["fetched"] += 1
        target.mkdir(parents=True, exist_ok=True)
        state["installed"] = True
    monkeypatch.setattr(run, "install_wheels", install)
    return state


def test_from_the_menu_with_no_terminal_it_explains_instead_of_asking(no_qt):
    with pytest.raises(run.Refused, match="python-pyqt6"):
        run.ensure_pyqt(tty_open=lambda: None)
    assert no_qt["fetched"] == 0


def test_choosing_the_download_is_remembered_for_the_next_python(no_qt):
    got = run.ensure_pyqt(tty_open=lambda: Answers(""), ask=lambda c, w, t: "wheels")
    assert got == run.pyqt_dir() and run.chose_wheels_marker().exists()
    # A Python upgrade later: the sip it had no longer loads. From the menu,
    # with no terminal, it is fetched again without asking.
    no_qt["installed"] = False
    got = run.ensure_pyqt(tty_open=lambda: None)
    assert got == run.pyqt_dir() and no_qt["fetched"] == 2


def test_quitting_installs_nothing(no_qt):
    with pytest.raises(run.Refused, match="Nothing was installed"):
        run.ensure_pyqt(tty_open=lambda: Answers("3"), ask=lambda c, w, t: "quit")
    assert no_qt["fetched"] == 0 and not run.chose_wheels_marker().exists()


def test_the_system_pyqt_wins(monkeypatch):
    monkeypatch.setattr(run, "qt_importable", lambda extra=None: extra is None)
    assert run.ensure_pyqt(tty_open=lambda: pytest.fail("asked")) is None


def test_a_real_terminal_can_be_asked():
    """A terminal is not seekable: opening it "r+" in text mode fails, and
    that once made every curl run print the hint instead of asking."""
    import os
    leader, follower = os.openpty()
    try:
        with run.Terminal(os.ttyname(follower)) as tty:
            os.write(leader, b"2\n")
            assert tty.readline() == "2\n"
            tty.write("Choose [1]: ")
            tty.flush()
            seen = b""
            while b"Choose [1]: " not in seen:      # after the echo of "2"
                seen += os.read(leader, 100)
    finally:
        os.close(leader)
        os.close(follower)
