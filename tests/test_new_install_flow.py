"""New prefix's install, through the window's own methods: a real worker
thread and real signals, with the engine and the message boxes stood in."""
import time
import types

import pytest


@pytest.fixture
def flow(window, monkeypatch):
    w, _reg, _log = window
    from PyQt6.QtCore import QCoreApplication
    from PyQt6.QtWidgets import QApplication

    import AffinityLinuxManager as app
    qapp = QApplication.instance() or QApplication([])
    calls = []
    w.state_panel = types.SimpleNamespace(set_banner=lambda t: calls.append(("banner", t)),
                                          refresh=lambda: calls.append(("refresh",)),
                                          set_busy=lambda b: calls.append(("busy", b)))
    for name in ("install_prefix", "_install_step", "_installed", "_run_task"):
        setattr(w, name, types.MethodType(getattr(app.ManagerWindow, name), w))
    w._refuse = lambda exc: calls.append(("refused", str(exc)))
    w._default_if_none = lambda n: calls.append(("default", n))
    w._maybe_offer_carry = lambda: calls.append(("carry",))
    w._select_name = lambda n: None
    w.start_and_check = lambda: calls.append(("start",))
    w.delete_selected = lambda: calls.append(("remove",))
    answers = []

    def exec_(box):
        label = answers.pop(0)
        box._clicked = next((b for b in box.buttons() if b.text() == label), None)
        calls.append(("box", box.windowTitle()))
    real_box = app.message_box
    monkeypatch.setattr(app, "message_box", lambda _parent, *a: real_box(None, *a))
    # The window here is a stand-in, which Qt cannot take as a parent.
    real_asker, real_steps = app.Asker, app.StepSignal
    monkeypatch.setattr(app, "Asker", lambda _parent=None: real_asker())
    monkeypatch.setattr(app, "StepSignal", lambda _parent=None: real_steps())
    monkeypatch.setattr(app.QMessageBox, "exec", exec_)
    monkeypatch.setattr(app.QMessageBox, "clickedButton", lambda box: box._clicked)

    def wait(title=None):
        deadline = time.time() + 10
        while time.time() < deadline:
            QCoreApplication.processEvents()
            if w.lock.held is None and any(c[0] == "box" and title in (None, c[1]) for c in calls):
                return
            time.sleep(0.01)
        raise AssertionError(f"the install never finished: {calls}")
    return types.SimpleNamespace(w=w, app=app, calls=calls, answers=answers, wait=wait, qapp=qapp)


def comp(key, title):
    return types.SimpleNamespace(key=key, title=title)


def test_steps_show_the_banner_and_the_end_offers_start_and_check(flow, monkeypatch):
    seen = {}

    def install_new(ctx, skip, on_step):
        seen.update(options=dict(ctx.options), skip=skip)
        for c in (comp("wine", "Wine"), comp("affinity", "Affinity")):
            on_step(c, "start")
            if c.key == "affinity":                      # as the real step does
                ctx.note("Downloading Affinity: 10 of 650 MB")
                ctx.note("Affinity's setup window is open: click Install in it, then Close "
                         "when it says it is done.")
                ctx.note("")
            on_step(c, "done")
        return []
    monkeypatch.setattr(flow.app.setup_checks, "install_new", install_new)
    flow.answers.append("Start and check")
    flow.w.install_prefix("Managed", {"wine_build": "11.22-r3"}, {"webview2"})
    flow.wait()
    assert seen["options"]["wine_build"] == "11.22-r3" and seen["skip"] == {"webview2"}
    banners = [c[1] for c in flow.calls if c[0] == "banner"]
    assert banners.index("Downloading Affinity: 10 of 650 MB") < next(
        i for i, b in enumerate(banners) if "click Install" in b)   # not "open" while downloading
    assert banners[-1] == ""
    order = [c[0] for c in flow.calls if c[0] in ("default", "carry", "box", "start")]
    assert order == ["default", "carry", "box", "start"]     # settings before the first start
    busy = [c[1] for c in flow.calls if c[0] == "busy"]
    assert busy[0] is True and busy[-1] is False             # the panel is held, then given back


def test_a_failure_keeps_the_prefix_and_retry_runs_again(flow, monkeypatch):
    runs = []

    def install_new(ctx, skip, on_step):
        runs.append(1)
        if len(runs) == 1:
            raise flow.app.setup_engine.InstallError("the download stopped")
        return []
    monkeypatch.setattr(flow.app.setup_checks, "install_new", install_new)
    flow.answers.extend(["Retry", "Close"])
    flow.w.install_prefix("Managed", {}, set())
    flow.wait("Affinity is installed")   # after the retry, which succeeds
    assert len(runs) == 2 and ("default", "Managed") in flow.calls


def test_remove_is_offered_after_a_failure(flow, monkeypatch):
    def install_new(ctx, skip, on_step):
        raise flow.app.setup_engine.InstallError("no")
    monkeypatch.setattr(flow.app.setup_checks, "install_new", install_new)
    flow.answers.append("Remove this prefix…")
    flow.w.install_prefix("Managed", {}, set())
    flow.wait()
    assert ("remove",) in flow.calls and not any(c[0] == "default" for c in flow.calls)


def test_the_choices_outlive_a_failure_and_update_all_carries_on_with_them(flow, monkeypatch, tmp_path):
    from affinity_manager import registry
    own = tmp_path / "Affinity-x64-3.2.3.exe"
    runs = []

    def install_new(ctx, skip, on_step):
        runs.append((dict(ctx.options), set(skip)))
        if len(runs) == 1:
            raise flow.app.setup_engine.InstallError("the download stopped")
        return []
    monkeypatch.setattr(flow.app.setup_checks, "install_new", install_new)
    flow.answers.append("Close")
    flow.w.install_prefix("Managed", {"wine_build": "11.21-r6", "affinity_installer": own,
                                      "desktop_scale": 1.5}, {"webview2"})
    flow.wait("Install not finished")
    # A later session: a fresh registry read from disk.
    reg = registry.Registry(flow.w.reg.path)
    options, skip = registry.install_pending(reg.by_name("Managed"))
    assert options == {"wine_build": "11.21-r6", "affinity_installer": own, "desktop_scale": 1.5}
    assert skip == {"webview2"}

    # Update all on that prefix carries the install on, not a plain fix.
    flow.w.reg = reg
    flow.w.selected_entry = lambda: reg.by_name("Managed")
    flow.w.fix_components = types.MethodType(flow.app.ManagerWindow.fix_components, flow.w)
    flow.answers.append("Close")
    flow.w.fix_components(None)
    flow.wait("Affinity is installed")
    assert runs[1][0]["affinity_installer"] == own and runs[1][1] == {"webview2"}
    assert "install_pending" not in registry.Registry(flow.w.reg.path).by_name("Managed")
