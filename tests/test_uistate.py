"""The remembered layout: what comes back, and what never does."""
import pytest

from affinity_manager import settings, uistate


@pytest.fixture
def store(monkeypatch):
    data = {}
    monkeypatch.setattr(settings, "get", lambda k, d=None: data.get(k, d))
    monkeypatch.setattr(settings, "set", lambda k, v: data.__setitem__(k, v))
    return data


def test_everything_lives_under_one_key_and_reset_clears_only_that(store):
    store["base_dir"] = "/somewhere"
    uistate.put("selected-prefix", "Main")
    uistate.put_bytes("main-window", b"\x01\x02")
    assert set(store) == {"base_dir", uistate.KEY}
    uistate.reset()
    assert uistate.get("selected-prefix") is None and uistate.get_bytes("main-window") is None
    assert store["base_dir"] == "/somewhere"


def test_qt_blobs_round_trip_and_junk_is_ignored(store):
    uistate.put_bytes("prefix-columns", bytes(range(256)))
    assert uistate.get_bytes("prefix-columns") == bytes(range(256))
    uistate.put("prefix-columns", "not hex")
    assert uistate.get_bytes("prefix-columns") is None


def test_a_picker_opens_in_its_last_folder_while_it_exists(store, tmp_path):
    home = tmp_path / "home"
    chosen = tmp_path / "Downloads" / "Affinity.AppImage"
    chosen.parent.mkdir()
    chosen.write_text("")
    assert uistate.start_dir("appimage", home) == str(home)
    uistate.remember_dir("appimage", chosen)              # a file: its folder
    assert uistate.start_dir("appimage", home) == str(chosen.parent)
    assert uistate.start_dir("adopt-prefix", home) == str(home)   # per picker
    chosen.unlink()
    chosen.parent.rmdir()
    assert uistate.start_dir("appimage", home) == str(home)


def test_a_dialog_size_is_clamped_to_the_screen(store):
    assert uistate.dialog_size("BackupDialog") is None
    uistate.put_dialog_size("BackupDialog", 3000, 700)
    assert uistate.dialog_size("BackupDialog") == (3000, 700)
    assert uistate.clamp(3000, 700, 1920, 1040) == (1920, 700)
    uistate.put("size:BackupDialog", ["x", 2])
    assert uistate.dialog_size("BackupDialog") is None


def test_an_unchanged_value_is_not_written_again(store, monkeypatch):
    writes = []
    real = settings.set
    monkeypatch.setattr(settings, "set", lambda k, v: (writes.append(k), real(k, v)))
    uistate.put("selected-prefix", "Main")
    uistate.put("selected-prefix", "Main")
    assert len(writes) == 1
