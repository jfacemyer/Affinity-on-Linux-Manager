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
    w.state_panel = types.SimpleNamespace(
        set_banner=lambda t: calls.append(("banner", t)),
        refresh=lambda: calls.append(("refresh",)),
        set_busy=lambda b: calls.append(("busy", b)),
        begin_install=lambda path, skip: calls.append(("begin",)),
        end_install=lambda: calls.append(("end",)),
        install_step=lambda key, word="Installing", pct=-1: calls.append(("row", key, word)),
        install_activity=lambda word, pct=-1: calls.append(("activity", word, pct)),
        set_install_state=lambda state, title="": calls.append(("state", state)),
        set_install_line=lambda text: None,
        installing=lambda: False,
        set_resumable=lambda on: calls.append(("resumable", on)))
    w._restatus = lambda name: None
    w.background_status = types.SimpleNamespace(
        setText=lambda t: calls.append(("background", t)), setVisible=lambda on: None)
    for name in ("install_prefix", "_install_step", "_installed", "_run_task", "_install_log",
                 "_install_activity", "_install_pause", "_install_paused", "_install_cancel",
                 "_appimage_owns", "_default_after_install",
                 "_show_background"):
        setattr(w, name, types.MethodType(getattr(app.ManagerWindow, name), w))
    w._refuse = lambda exc: calls.append(("refused", str(exc)))
    w._default_if_none = lambda n: calls.append(("default", n))
    w._apply_default = lambda plan, quiet=False: calls.append(("made default", plan.to_name, quiet))
    w._claim_sign_in = lambda n, path, ask=False: calls.append(("sign-in", n, ask))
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


def test_cancel_stops_between_steps_without_a_box_and_the_list_says_so(flow, monkeypatch):
    """Cancel is taken at the next step boundary; the prefix is kept, with
    its stop recorded, and no "not finished" box is shown for it."""
    import threading

    from affinity_manager import prefixstate
    started = threading.Event()
    go_on = threading.Event()

    def install_new(ctx, skip, on_step):
        for c in (comp("wine", "Wine"), comp("affinity", "Affinity")):
            ctx.checkpoint()
            on_step(c, "start")
            if c.key == "wine":
                started.set()
                go_on.wait(5)          # the step runs on while Cancel is asked for
            on_step(c, "done")
        return []
    monkeypatch.setattr(flow.app.setup_checks, "install_new", install_new)
    monkeypatch.setattr(flow.app.QMessageBox, "question",
                        lambda *a, **k: flow.app.QMessageBox.StandardButton.Yes)
    flow.w.install_prefix("Managed", {}, set())
    assert started.wait(5)
    flow.w._install_cancel()
    assert ("state", "cancelling") in flow.calls
    go_on.set()
    from PyQt6.QtCore import QCoreApplication
    deadline = time.time() + 10
    while flow.w.lock.held is not None and time.time() < deadline:
        QCoreApplication.processEvents()
        time.sleep(0.01)
    assert flow.w.lock.held is None
    assert not any(c[0] == "box" for c in flow.calls)
    assert not any(c[:2] == ("row", "affinity") for c in flow.calls)   # never started
    entry = flow.w.reg.by_name("Managed")
    assert entry["install_pending"]["stopped"]["reason"] == "cancelled"
    state = prefixstate.classify(entry["path"], entry=entry, facts={"exists": True, "is_prefix": True})
    assert state.name == prefixstate.STOPPED and state.label == "Install cancelled"


def test_pause_waits_at_the_next_step_and_resume_carries_on(flow, monkeypatch):
    import threading
    first_done = threading.Event()
    go_on = threading.Event()
    ran = []

    def install_new(ctx, skip, on_step):
        for c in (comp("wine", "Wine"), comp("affinity", "Affinity")):
            ctx.checkpoint()
            ran.append(c.key)
            on_step(c, "start")
            if c.key == "wine":
                first_done.set()
                go_on.wait(5)
            on_step(c, "done")
        return []
    monkeypatch.setattr(flow.app.setup_checks, "install_new", install_new)
    flow.answers.append("Close")
    flow.w.install_prefix("Managed", {}, set())
    assert first_done.wait(5)
    flow.w._install_pause()
    assert ("state", "pausing") in flow.calls
    go_on.set()
    from PyQt6.QtCore import QCoreApplication
    deadline = time.time() + 5
    while ("state", "paused") not in flow.calls and time.time() < deadline:
        QCoreApplication.processEvents()
        time.sleep(0.01)
    assert ("state", "paused") in flow.calls and ran == ["wine"]
    assert flow.w.reg.by_name("Managed").get("paused") is True
    flow.w._install_pause()                     # Resume
    flow.wait("Affinity is installed")
    assert ran == ["wine", "affinity"]
    assert "paused" not in flow.w.reg.by_name("Managed")


def test_log_lines_name_what_a_step_is_doing():
    import AffinityLinuxManager as app
    assert app.install_activity("Getting Wine 12.0-rc1-r2") == "Downloading"
    assert app.install_activity("Running winetricks dotnet48 (this can take several minutes)") == "Installing"
    assert app.install_activity("Updating the prefix for this Wine (wineboot)") == "Setting up"
    assert app.install_activity("Set Wine's renderer to Vulkan") is None


@pytest.mark.parametrize("choice, expected", [
    (True, ("made default", "Managed", True)),
    (False, ("sign-in", "Managed", True)),
    (None, ("default", "Managed")),
])
def test_the_new_prefix_becomes_the_default_unless_unchecked(flow, monkeypatch, choice, expected):
    # Checked (the box's default): the Default, even over another prefix's.
    # Unchecked: left alone, only the sign-in link. An install started by a
    # manager without the box: the old rule, the Default only when there is none.
    monkeypatch.setattr(flow.app.setup_checks, "install_new", lambda ctx, skip, on_step: [])
    monkeypatch.setattr(flow.app.defaultentry, "plan",
                        lambda name, path: types.SimpleNamespace(to_name=name))
    flow.answers.append("Close")
    options = {} if choice is None else {"make_default": choice}
    flow.w.install_prefix("Managed", options, set())
    flow.wait()
    made = [c for c in flow.calls if c[0] in ("made default", "sign-in", "default")]
    assert made == [expected]


def test_background_downloads_show_under_the_step_and_go_when_it_ends(flow, monkeypatch):
    def install_new(ctx, skip, on_step):
        ctx.background("Downloading in the background: Affinity's installer, 12 of 650 MB")
        on_step(comp("wine", "Wine"), "start")
        on_step(comp("wine", "Wine"), "done")
        return []
    monkeypatch.setattr(flow.app.setup_checks, "install_new", install_new)
    flow.answers.append("Close")
    flow.w.install_prefix("Managed", {}, set())
    flow.wait()
    shown = [c[1] for c in flow.calls if c[0] == "background"]
    assert shown[0] == "Downloading in the background: Affinity's installer, 12 of 650 MB"
    assert shown[-1] == ""
