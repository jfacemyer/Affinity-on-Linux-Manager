"""Update Affinity (decision 16): the daily release check, the row's advice
and choices, the update with its automatic backup, and Undo update."""
import types
from pathlib import Path

import pytest

from affinity_manager import affinityupdate, backups, release
from affinity_manager.setup import affinity_setup, checks
from affinity_manager.setup.engine import InstallError, State
from tests.test_setup_repair import env  # noqa: F401 -- the fixture

AFF = next(c for c in checks.components() if c.key == "affinity")


def test_newer_compares_versions_and_never_guesses():
    assert affinityupdate.newer("3.3.4.5100", "3.3.3.5004")
    assert not affinityupdate.newer("3.3.3.5004", "3.3.3.5004")
    assert not affinityupdate.newer("3.3.2", "3.3.3.5004")
    assert not affinityupdate.newer(None, "3.3.3") and not affinityupdate.newer("3.3.4", None)


def test_the_check_is_daily_and_offline_is_silence():
    assert affinityupdate.due() and affinityupdate.latest() is None

    def offline():
        raise release.Unknown("the download server could not be reached")
    assert affinityupdate.check(offline) is None and affinityupdate.latest() is None
    got = affinityupdate.check(lambda: release.Release("3.3.4.5100", "2026-12-01"), now=1000.0)
    assert got is not None and got["version"] == "3.3.4.5100"
    assert affinityupdate.latest()["published"] == "2026-12-01"
    assert not affinityupdate.due(now=1000.0 + 3600)
    assert affinityupdate.due(now=1000.0 + affinityupdate.DAY)
    assert affinityupdate.check(offline) is None
    assert affinityupdate.latest()["version"] == "3.3.4.5100"      # the last answer stands


def test_seen_says_when_the_version_changed(tmp_path):
    assert affinityupdate.seen(tmp_path, "3.3.3.5004") is None      # first sight
    assert affinityupdate.seen(tmp_path, "3.3.3.5004") is None
    assert affinityupdate.seen(tmp_path, "3.3.4.5100") == "3.3.3.5004"
    assert affinityupdate.seen(tmp_path, None) is None


def test_an_update_out_is_advice_with_update_first(env):  # noqa: F811
    env.ctx.options["affinity_latest"] = {"version": "3.3.4.5100", "published": "2026-12-01"}
    st = AFF.status(env.ctx)
    assert st.state is State.OK and st.advice == "Update"
    assert st.detail == "Affinity 3.3.3.5004; 3.3.4.5100 is out (2026-12-01)"
    assert [(c.label, c.primary) for c in AFF.choices(st)] == [
        ("Update to 3.3.4.5100", True), ("Update a copy instead", False),
        ("Update from an installer file of your own…", False)]
    assert "affinity" not in [c.key for c, *_ in checks.fix(env.ctx, None)]   # not in Update all


def test_up_to_date_offers_only_an_installer_of_his_own(env):  # noqa: F811
    """R26: an update from a file he has is always there, when Affinity is."""
    env.ctx.options["affinity_latest"] = {"version": "3.3.3.5004"}
    st = AFF.status(env.ctx)
    assert not st.advice and [c.key for c in AFF.choices(st)] == ["update-file"]
    assert AFF.choices_label(st) == "Update…"


@pytest.fixture
def updating(env, monkeypatch, tmp_path):  # noqa: F811
    """A setup that moves Affinity to 3.3.4.5100, and backups that are only
    folders with a manifest."""
    versions = {"now": "3.3.3.5004"}
    monkeypatch.setattr(checks.probe, "affinity_version", lambda _p: versions["now"])
    monkeypatch.setattr(affinityupdate.probe, "affinity_version", lambda _p: versions["now"])

    def setup(ctx):
        old, versions["now"] = versions["now"], "3.3.4.5100"
        return old, versions["now"]
    monkeypatch.setattr(affinity_setup, "update", setup)
    made, removed = [], []

    def back_up(name, prefix, to_version, *, location=None, progress=None):
        path = tmp_path / "backups" / f"{name}-{len(made)}"
        path.mkdir(parents=True)
        (path / backups.MANIFEST).write_text("{}")
        made.append(path)
        return types.SimpleNamespace(path=path)
    monkeypatch.setattr(affinityupdate, "back_up", back_up)
    owner = {"path": str(env.prefix)}
    monkeypatch.setattr(backups, "read", lambda p: types.SimpleNamespace(
        path=Path(p), prefix_path=owner["path"], prefix_name="Work"))
    monkeypatch.setattr(backups, "remove", lambda b: removed.append(b.path))
    env.ctx.options.update(name="Work", affinity_latest={"version": "3.3.4.5100"})
    env.versions, env.made, env.removed, env.owner = versions, made, removed, owner
    return env


def test_an_update_backs_up_first_and_offers_undo(updating):
    u = updating
    notes = checks.choose(u.ctx, "affinity", "update", "3.3.4.5100")
    assert notes[0] == "Affinity updated from 3.3.3.5004 to 3.3.4.5100."
    assert len(u.made) == 1 and u.removed == []
    rec = affinityupdate.record(u.prefix)
    assert rec is not None and rec.backup == u.made[0] and rec.from_version == "3.3.3.5004"
    st = AFF.status(u.ctx)
    assert [c.label for c in AFF.choices(st)] == ["Update from an installer file of your own…",
                                                  "Undo update (back to 3.3.3.5004)"]


def test_the_next_update_deletes_the_backup_from_the_one_before(updating, monkeypatch):
    u = updating
    checks.choose(u.ctx, "affinity", "update", "3.3.4.5100")
    u.versions["now"] = "3.3.4.5100"
    u.ctx.options["affinity_latest"] = {"version": "3.3.5.6000"}

    monkeypatch.setattr(affinity_setup, "update", lambda ctx: ("3.3.4.5100", "3.3.5.6000"))
    notes = checks.update_affinity(u.ctx)
    assert u.removed == [u.made[0]] and affinityupdate.record(u.prefix).backup == u.made[1]
    assert any("update before" in n for n in notes)


def test_a_setup_that_changes_nothing_keeps_no_backup(updating, monkeypatch):
    u = updating
    monkeypatch.setattr(affinity_setup, "update", lambda ctx: ("3.3.3.5004", "3.3.3.5004"))
    with pytest.raises(InstallError, match="still 3.3.3.5004"):
        checks.update_affinity(u.ctx)
    assert u.removed == u.made and affinityupdate.record(u.prefix) is None


def test_no_backup_no_update(updating, monkeypatch):
    u = updating

    def full(*a, **k):
        raise backups.BackupError("not enough space")
    monkeypatch.setattr(affinityupdate, "back_up", full)
    monkeypatch.setattr(affinity_setup, "update", lambda ctx: pytest.fail("updated without a backup"))
    with pytest.raises(InstallError, match="was not updated: not enough space"):
        checks.update_affinity(u.ctx)


def test_a_copy_is_updated_without_a_backup(updating):
    u = updating
    notes = checks.choose(u.ctx, "affinity", "update-copy", "3.3.4.5100")
    assert u.made == [] and affinityupdate.record(u.prefix) is None
    assert notes == ["Affinity updated from 3.3.3.5004 to 3.3.4.5100."]


def test_undo_restores_and_is_not_offered_twice(updating, monkeypatch):
    u = updating
    checks.choose(u.ctx, "affinity", "update", "3.3.4.5100")
    restored = []
    monkeypatch.setattr(backups, "plan_restore", lambda b, target=None: ("plan", b.path, target))
    monkeypatch.setattr(backups, "restore", lambda plan, progress=None, discard_replaced=False:
                        (restored.append((plan, discard_replaced)), ["ok"])[1])
    u.versions["now"] = "3.3.3.5004"
    notes = checks.choose(u.ctx, "affinity", "undo", "3.3.3.5004")
    # The replaced Affinity is the update being undone: not kept (R91).
    assert restored == [(("plan", u.made[0], u.prefix), True)]
    assert notes[0] == "Work is back on Affinity 3.3.3.5004."
    assert affinityupdate.record(u.prefix).undone
    assert not any(c.key == "undo" for c in AFF.choices(AFF.status(u.ctx)))


def test_the_record_lives_under_the_managers_own_key():
    assert checks.MANAGER_KEY == affinityupdate.MANAGER_KEY


def test_the_managers_own_update_is_not_reported_as_a_surprise(updating):
    u = updating
    affinityupdate.seen(u.prefix, "3.3.3.5004")
    checks.update_affinity(u.ctx)
    assert affinityupdate.seen(u.prefix, "3.3.4.5100") is None


def test_the_next_update_keeps_another_prefixs_backup(updating, monkeypatch):
    # R70: a clone carried the original's record, and its update deleted the
    # original's backup.
    u = updating
    checks.choose(u.ctx, "affinity", "update", "3.3.4.5100")
    u.owner["path"] = "/somewhere/else/Original"
    u.versions["now"] = "3.3.4.5100"
    u.ctx.options["affinity_latest"] = {"version": "3.3.5.6000"}
    monkeypatch.setattr(affinity_setup, "update", lambda ctx: ("3.3.4.5100", "3.3.5.6000"))
    notes = checks.update_affinity(u.ctx)
    assert u.removed == [] and any("another prefix's" in n for n in notes)


def test_clear_record_forgets_the_update(updating):
    u = updating
    checks.choose(u.ctx, "affinity", "update", "3.3.4.5100")
    assert affinityupdate.record(u.prefix) is not None
    affinityupdate.clear_record(u.prefix)
    assert affinityupdate.record(u.prefix) is None


@pytest.mark.parametrize("where", ["/mnt/Données/Backups/Work-1", "/mnt/Резерв/作業/Work-1"])
def test_the_record_survives_a_path_outside_ascii(tmp_path, where):
    # R75: Latin-1 was mangled by Wine; Cyrillic and CJK raised.
    prefix = tmp_path / "p"
    prefix.mkdir()
    (prefix / "user.reg").write_text("WINE REGISTRY Version 2\n")
    affinityupdate.write_record(prefix, affinityupdate.Record(Path(where), "3.3.3", "3.3.4", False))
    raw = (prefix / "user.reg").read_bytes()
    assert raw.isascii() and b"\\x" in raw
    rec = affinityupdate.record(prefix)
    assert rec is not None and str(rec.backup) == where


def test_the_backup_is_recorded_even_when_a_repair_after_it_fails(updating, monkeypatch):
    # R79: the record was written only after fix() returned.
    u = updating

    def broken(*_a, **_k):
        raise checks.InstallError("the loader step failed")
    monkeypatch.setattr(checks, "fix", broken)
    with pytest.raises(checks.InstallError):
        checks.update_affinity(u.ctx)
    rec = affinityupdate.record(u.prefix)
    assert rec is not None and rec.backup == u.made[0] and rec.to_version == "3.3.4.5100"


# ── an Affinity newer than any tested with this manager ──────────────────────

def _tested_up_to(env, version):  # noqa: F811
    import dataclasses
    env.ctx.options["catalog"] = dataclasses.replace(env.ctx.options["catalog"],
                                                     affinity_tested=version)


def test_the_shipped_catalog_names_the_newest_tested_affinity():
    from affinity_manager.setup import catalog
    cat = catalog.load()
    assert cat.affinity_tested and not cat.untested_affinity(cat.affinity_tested)
    assert cat.untested_affinity(cat.affinity_tested + "1")       # a later build
    assert not cat.untested_affinity("3.3.0.4850") and not cat.untested_affinity(None)
    with pytest.raises(catalog.CatalogError, match="affinity_tested"):
        catalog.parse({"schema": 1, "affinity_tested": "latest", "wine": [
            {"id": "w", "version": "1", "revision": 1, "recommended": True,
             "url": "https://x/w.tar.xz", "sha256": "0" * 64, "size": 1}]})


def test_an_untested_release_out_says_so_and_how_to_report(env):  # noqa: F811
    _tested_up_to(env, "3.3.3.5004")
    env.ctx.options["affinity_latest"] = {"version": "3.3.4.5100", "published": "2026-12-01"}
    st = AFF.status(env.ctx)
    assert st.advice == "Update"
    assert st.detail == ("Affinity 3.3.3.5004; 3.3.4.5100 is out (2026-12-01), "
                         "not yet tested with this manager")
    update = AFF.choices(st)[0]
    assert "will probably work" in update.tooltip and affinityupdate.ISSUES_URL in update.tooltip


def test_a_tested_release_out_says_nothing_more(env):  # noqa: F811
    _tested_up_to(env, "3.3.4.5100")
    env.ctx.options["affinity_latest"] = {"version": "3.3.4.5100"}
    st = AFF.status(env.ctx)
    assert "tested" not in st.detail and "tested" not in AFF.choices(st)[0].tooltip


def test_an_untested_affinity_already_installed_is_advice(env, monkeypatch):  # noqa: F811
    """Affinity's own updater, or a setup file of his own, can install one."""
    _tested_up_to(env, "3.3.2.4940")
    st = AFF.status(env.ctx)
    assert st.state is State.OK and st.advice == "Untested"
    assert "not yet tested" in st.detail and "issue" in st.detail


def test_an_update_to_an_untested_release_asks_first(updating):
    u = updating
    _tested_up_to(u, "3.3.3.5004")
    asked = []
    u.ctx.ask = lambda title, text: asked.append((title, text)) or False
    notes = checks.update_affinity(u.ctx)
    assert notes == ["Affinity was not updated: 3.3.4.5100 is not tested yet."]
    assert u.made == [] and u.versions["now"] == "3.3.3.5004"
    assert "will probably work" in asked[0][1] and affinityupdate.ISSUES_URL in asked[0][1]

    u.ctx.ask = lambda title, text: True
    notes = checks.update_affinity(u.ctx)
    assert notes[0] == "Affinity updated from 3.3.3.5004 to 3.3.4.5100."
    assert affinityupdate.untested_note("3.3.4.5100") in notes


def test_an_update_to_a_tested_release_does_not_ask(updating):
    u = updating
    _tested_up_to(u, "3.3.4.5100")
    u.ctx.ask = lambda title, text: pytest.fail("asked about a tested release")
    assert checks.update_affinity(u.ctx)[0].startswith("Affinity updated")


def test_a_new_install_of_an_untested_release_logs_the_note(env, monkeypatch):  # noqa: F811
    _tested_up_to(env, "3.3.3.5004")
    monkeypatch.setattr(affinity_setup, "install", lambda ctx: None)
    monkeypatch.setattr(checks.probe, "affinity_version", lambda _p: "3.3.4.5118")
    logged = []
    env.ctx.log = logged.append
    AFF.install(env.ctx)
    assert logged == [affinityupdate.untested_note("3.3.4.5118")]


# ── R92: the backup's name and its progress ──────────────────────────────────

def test_an_installer_file_of_his_own_names_the_backup_by_its_version(updating, monkeypatch):
    u = updating
    named = []
    real = affinityupdate.back_up

    def back_up(name, prefix, to_version, **kw):
        named.append(to_version)
        return real(name, prefix, to_version, **kw)
    monkeypatch.setattr(affinityupdate, "back_up", back_up)
    monkeypatch.setattr(checks.release, "of_file", lambda path: release.Release("3.3.4.5118"))
    u.ctx.options["affinity_installer"] = "/somewhere/Affinity-x64-3.3.4.5118.exe"
    checks.update_affinity(u.ctx)

    def unreadable(path):
        raise release.Unknown("not a Windows program")
    monkeypatch.setattr(checks.release, "of_file", unreadable)
    u.versions["now"] = "3.3.3.5004"
    checks.update_affinity(u.ctx)
    assert named == ["3.3.4.5118", "the setup in Affinity-x64-3.3.4.5118.exe"]


def test_the_backup_notes_each_percentage_once(updating, monkeypatch):
    u = updating
    real = affinityupdate.back_up

    def back_up(name, prefix, to_version, *, location=None, progress=None):
        assert progress is not None
        for pct in (0, 0, 0, 1, 1, 5, 5, 5, 100, 100):
            progress(pct)
        return real(name, prefix, to_version, location=location)
    monkeypatch.setattr(affinityupdate, "back_up", back_up)
    noted = []
    u.ctx.note = noted.append
    checks.update_affinity(u.ctx)
    assert [n for n in noted if n.startswith("Backing up")] == [
        f"Backing up before the update: {p}%" for p in (0, 1, 5, 100)]
