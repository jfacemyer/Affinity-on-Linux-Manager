"""R44: changing the base folder carries the manager's data, or changes nothing."""
import json

import pytest

from affinity_manager import basemove, registry


@pytest.fixture
def bases(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "config_path", lambda: tmp_path / "config" / "base_dir")
    monkeypatch.delenv(registry.ENV_BASE_DIR, raising=False)
    old = tmp_path / "old"
    meta = old / registry.MANAGER_SUBDIR
    (meta / "logs").mkdir(parents=True)
    (meta / "logs" / "P.log").write_text("log")
    (meta / "sign-in").mkdir()
    (meta / "prefixes.json").write_text(json.dumps({"version": 1, "prefixes": [
        {"name": "P", "path": str(tmp_path / "prefixes" / "P"), "log": str(meta / "logs" / "P.log")}]}))
    (old / "Backups").mkdir()
    registry.set_base_dir(old)
    return old, tmp_path / "new"


def test_the_list_logs_and_router_move_with_the_base(bases):
    old, new = bases
    notes = basemove.change_base(new)
    assert notes and registry.base_dir() == new.resolve()
    reg = registry.Registry()                      # the new base's list
    entry = reg.by_name("P")
    assert entry is not None
    assert entry["log"] == str(new.resolve() / "Manager" / "logs" / "P.log")
    assert (new / "Manager" / "sign-in").is_dir() and not (old / "Manager").exists()
    settings = json.loads((new / "Manager" / "settings.json").read_text())
    assert settings["backup_location"] == str(old / "Backups")     # backups stay put


def test_a_folder_with_its_own_list_is_refused_and_nothing_changes(bases):
    old, new = bases
    (new / "Manager").mkdir(parents=True)
    (new / "Manager" / "prefixes.json").write_text("{}")
    with pytest.raises(basemove.CannotChangeBase):
        basemove.change_base(new)
    assert registry.base_dir() == old and (old / "Manager" / "prefixes.json").is_file()


def test_a_relative_path_is_made_absolute(bases, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    basemove.change_base("rel")
    assert registry.base_dir() == (tmp_path / "rel").resolve()
