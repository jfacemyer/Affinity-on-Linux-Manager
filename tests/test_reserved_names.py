"""R45: a new prefix may not take the name of the manager's own folders."""
import pytest

from affinity_manager import appimage, registry


@pytest.mark.parametrize("name", ["Store", "Backups", "Manager", "manager",
                                  "Affinity.previous", "x.backups", "x.removing"])
def test_the_managers_own_folder_names_are_refused(name):
    with pytest.raises(registry.InvalidName):
        registry.validate_name(name)


def test_ordinary_names_still_pass():
    for name in ("Affinity 3.3", "Store copy", "Backups2", "My.prefix"):
        assert registry.validate_name(name) == name


def test_the_suffixes_match_the_appimage_siblings():
    assert set(registry.RESERVED_SUFFIXES) == set(appimage.SIBLINGS)


def test_the_store_folder_is_one_of_them(tmp_path):
    from affinity_manager.setup import store
    assert store.root(tmp_path).name in registry.RESERVED_DIRS
