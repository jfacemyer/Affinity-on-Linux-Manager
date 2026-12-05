"""The Affinity document types and the thumbnailer, written from the files
shipped with the manager."""

from __future__ import annotations

import subprocess

import pytest

from affinity_manager import documenttypes


@pytest.fixture
def share(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    ran = []

    def run(argv, **_kw):
        ran.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(documenttypes.subprocess, "run", run)
    return tmp_path / "share", ran


def test_the_shipped_files_are_all_there():
    for name in (*documenttypes.TYPES, documenttypes.THUMBNAILER):
        assert (documenttypes.SOURCE / name).is_file(), name


def test_types_and_thumbnailer_are_written_and_the_database_rebuilt(share):
    share, ran = share
    assert documenttypes.install(share) == []
    for name in documenttypes.TYPES:
        dest = share / "mime" / "packages" / f"affinity-{name}"
        assert dest.read_bytes() == (documenttypes.SOURCE / name).read_bytes()
    thumb = (share / "thumbnailers" / documenttypes.THUMBNAILER).read_text()
    assert "MimeType=application/af;application/afdesign;application/afphoto;application/afpub;" in thumb
    assert ran == [["update-mime-database", str(share / "mime")]]
    assert not list(share.rglob("*.part"))


def test_an_old_copy_under_winemenubuilders_name_goes_only_when_it_is_ours(share):
    share, _ = share
    packages = share / "mime" / "packages"
    packages.mkdir(parents=True)
    ours = packages / "x-wine-extension-afphoto.xml"
    ours.write_bytes((documenttypes.SOURCE / ours.name).read_bytes())
    wines = packages / "x-wine-extension-afpub.xml"
    wines.write_text("<written by winemenubuilder/>")
    documenttypes.install(share)
    assert not ours.exists()
    assert wines.read_text() == "<written by winemenubuilder/>"


def test_a_failed_database_rebuild_is_reported(share, monkeypatch):
    share, _ = share
    monkeypatch.setattr(documenttypes.subprocess, "run", lambda argv, **_kw:
                        subprocess.CompletedProcess(argv, 1, "", "warning\nno space left"))
    assert documenttypes.install(share) == ["update-mime-database exited 1: no space left"]


def test_a_missing_tool_is_reported_not_raised(share, monkeypatch):
    share, _ = share
    def missing(argv, **_kw):
        raise FileNotFoundError("update-mime-database")

    monkeypatch.setattr(documenttypes.subprocess, "run", missing)
    problems = documenttypes.install(share)
    assert len(problems) == 1 and "could not run" in problems[0]


def test_an_unwritable_share_is_reported_not_raised(share):
    share, _ = share
    share.mkdir()
    (share / "mime").write_text("a file where a folder should be")
    problems = documenttypes.install(share)
    assert len(problems) == 1 and problems[0].startswith("Could not install")


@pytest.mark.parametrize("plugins, hint", [
    ("jpegthumbnail,affinity-on-linux", False),
    ("jpegthumbnail,imagethumbnail", True),
])
def test_dolphin_is_told_about_only_when_its_list_leaves_us_out(tmp_path, plugins, hint):
    (tmp_path / "dolphinrc").write_text(f"[General]\nX=1\n\n[PreviewSettings]\nPlugins={plugins}\n")
    assert (documenttypes.dolphin_hint(tmp_path) is not None) is hint


def test_no_dolphin_settings_means_nothing_to_say(tmp_path):
    assert documenttypes.dolphin_hint(tmp_path) is None
