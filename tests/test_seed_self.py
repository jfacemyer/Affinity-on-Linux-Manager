"""R47: Copy settings refuses its own destination as the source."""
import pytest

from affinity_manager import prefsseed


def settings(prefix):
    d = prefix / "drive_c" / "users" / "me" / "AppData" / "Roaming" / "Affinity" / "Affinity" / "3.0" / "Settings"
    d.mkdir(parents=True)
    (d / "Application.xml").write_text("<x/>")
    return d


def test_seeding_a_settings_folder_onto_itself_changes_nothing(tmp_path):
    dest = settings(tmp_path / "P")
    source = prefsseed.resolve_source(tmp_path / "P")
    assert source is not None
    with pytest.raises(ValueError):
        prefsseed.seed(source, dest, mode=prefsseed.REPLACE)
    assert (dest / "Application.xml").read_text() == "<x/>"
    assert prefsseed.aside_of(dest) is None


def test_is_within(tmp_path):
    assert prefsseed.is_within(tmp_path / "P" / "drive_c", tmp_path / "P")
    assert prefsseed.is_within(tmp_path / "P", tmp_path / "P")
    assert not prefsseed.is_within(tmp_path / "Q", tmp_path / "P")
