"""Serif's setup window brought forward (O6). xdotool is faked throughout:
no test touches the desktop's windows."""
import threading

from affinity_manager.setup import raisewindow


class FakeX:
    def __init__(self, windows, after=0):
        self.windows = windows            # id -> pid
        self.after = after                # searches before the window shows
        self.calls: list[list[str]] = []

    def __call__(self, argv):
        self.calls.append(argv)
        if argv[1] == "search":
            if self.after:
                self.after -= 1
                return ""
            return "\n".join(self.windows)
        if argv[1] == "getwindowpid":
            return str(self.windows[argv[2]])
        return ""


def test_the_window_of_this_prefix_is_activated(tmp_path):
    x = FakeX({"11": 100, "22": 200}, after=2)
    stop = threading.Event()
    stop.wait = lambda timeout=None: False                              # no real waiting
    lines = []
    assert raisewindow.bring_forward(tmp_path, stop, run=x, owns=lambda pid, _p: pid == 200,
                                     log=lines.append)
    assert ["xdotool", "windowactivate", "22"] in x.calls
    assert ["xdotool", "windowactivate", "11"] not in x.calls
    assert lines == ["Brought Affinity's setup window to the front"]


def test_another_prefixs_window_is_left_alone_and_it_gives_up(tmp_path):
    x = FakeX({"11": 100})
    stop = threading.Event()
    stop.wait = lambda timeout=None: False
    assert not raisewindow.bring_forward(tmp_path, stop, run=x, owns=lambda _pid, _p: False, wait=0.05)
    assert not any(c[1] == "windowactivate" for c in x.calls)


def test_without_xdotool_nothing_runs(tmp_path):
    with raisewindow.while_setup_runs(tmp_path, which=lambda _n: None):
        pass                                     # conftest's guard fails any xdotool call


def test_a_process_is_matched_by_its_wineprefix(tmp_path, monkeypatch):
    environ = tmp_path / "environ"
    environ.write_bytes(b"HOME=/h\0WINEPREFIX=" + str(tmp_path / "pfx").encode() + b"/\0")
    real = raisewindow.Path

    def fake(p):
        return environ if str(p) == "/proc/42/environ" else real(p)
    monkeypatch.setattr(raisewindow, "Path", fake)
    assert raisewindow.in_prefix(42, real(tmp_path / "pfx"))
    assert not raisewindow.in_prefix(42, real(tmp_path / "other"))


def test_a_window_is_told_by_its_pid_or_unknown_without_xdotool():
    assert raisewindow.has_window(7, run=lambda argv: "123\n", which=lambda _n: "/x") is True
    assert raisewindow.has_window(7, run=lambda argv: "", which=lambda _n: "/x") is False
    assert raisewindow.has_window(7, which=lambda _n: None) is None
