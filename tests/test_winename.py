from affinity_manager import winename
from affinity_manager.setup import catalog


def test_our_builds_are_shown_under_the_name_their_downloads_carry():
    assert winename.shown("12.0-rc2-r2") == "AoL-Manager-Wine-12.0-rc2-r2"
    assert winename.shown("11.22-r4") == "AoL-Manager-Wine-11.22-r4"
    assert winename.shown("12.0-rc2-r2-test") == "AoL-Manager-Wine-12.0-rc2-r2-test"
    assert winename.titled("12.0-rc2-r2") == "AoL-Manager-Wine-12.0-rc2-r2"
    assert winename.shown("12.0-rc2-r2 (link)") == "AoL-Manager-Wine-12.0-rc2-r2 (link)"
    assert winename.titled("11.22-r4 (link)") == "AoL-Manager-Wine-11.22-r4 (link)"


def test_other_builds_keep_their_own_names():
    assert winename.shown("ElementalWarrior-wine-11.19") == "ElementalWarrior-wine-11.19"
    assert winename.titled("ElementalWarrior-wine-11.19") == "ElementalWarrior-wine-11.19"
    assert winename.titled("11.9") == "Wine 11.9"
    assert winename.shown(None) == "" and winename.shown("") == ""


def test_the_list_offers_only_the_latest_release_candidate():
    cat = catalog.load()
    assert [w.id for w in cat.wine] == ["12.0-rc3-r2"]
    assert cat.recommended_wine().id == "12.0-rc3-r2"
    assert cat.wine[0].file_name == "AoL-Manager-Wine-12.0-rc3-r2.tar.xz"


def test_the_released_catalog_offers_the_released_appimage():
    cat = catalog.load()
    assert (cat.appimage_repo, cat.appimage_tag) == ("", "")
