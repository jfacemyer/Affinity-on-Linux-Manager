"""Downloading the newest AppImage: where it is published (from the image's
own update info), whether it is newer, and a checked download that never
replaces a file."""
import hashlib
import json
import struct

import pytest

from affinity_manager import appimagefetch as af
from affinity_manager.appimage import AppImageError

INFO = "gh-releases-zsync|someone|Some-Repo|latest|Affinity-*-x86_64.AppImage.zsync"


def elf_with(tmp_path, info: str | None):
    """A minimal ELF64 with a section-name table and, optionally, .upd_info."""
    names = b"\0.shstrtab\0.upd_info\0"
    payload = (info.encode() + b"\0" * 8) if info is not None else b""
    data_off = 64
    names_off = data_off + len(payload)
    sh_off = names_off + len(names)
    shnum = 3 if info is not None else 2
    head = bytearray(64)
    head[:6] = b"\x7fELF\x02\x01"
    struct.pack_into("<Q", head, 0x28, sh_off)
    struct.pack_into("<HHH", head, 0x3A, 64, shnum, 1)
    sections = [bytes(64), struct.pack("<IIQQQQ", 1, 3, 0, 0, names_off, len(names)) + bytes(24)]
    if info is not None:
        sections.append(struct.pack("<IIQQQQ", 11, 7, 0, 0, data_off, len(payload)) + bytes(24))
    path = tmp_path / "Affinity-3.3.3-6-x86_64.AppImage"
    path.write_bytes(bytes(head) + payload + names + b"".join(sections))
    return path


def test_the_source_comes_from_the_images_update_info(tmp_path):
    image = elf_with(tmp_path, INFO)
    assert af.update_info(image) == INFO
    assert af.source_of(image) == af.Source("someone", "Some-Repo", "latest", "Affinity-*-x86_64.AppImage")


def test_without_update_info_the_default_is_used(tmp_path):
    assert af.source_of(elf_with(tmp_path, None)) == af.DEFAULT
    (tmp_path / "x").write_text("not an elf")
    assert af.source_of(tmp_path / "x") == af.DEFAULT and af.source_of(None) == af.DEFAULT
    assert af.parse("zsync|a|b") is None


def release_json(assets):
    return json.dumps({"tag_name": "3.3.3-7", "assets": assets}).encode()


def test_newest_takes_the_digest_or_the_sha256_file():
    sha = "ab" * 32
    got = af.newest(af.DEFAULT, lambda url: release_json([
        {"name": "Affinity-on-Linux-3.3.3-7-x86_64.AppImage", "browser_download_url": "https://e/a",
         "size": 10, "digest": f"sha256:{sha}"}]))
    assert (got.version, got.sha256, got.url) == ("3.3.3-7", sha, "https://e/a")

    def get(url):
        if url.endswith(".sha256"):
            return f"{sha}  Affinity-on-Linux-3.3.3-7-x86_64.AppImage\n".encode()
        return release_json([
            {"name": "Affinity-on-Linux-3.3.3-7-x86_64.AppImage.zsync", "browser_download_url": "https://e/z"},
            {"name": "Affinity-on-Linux-3.3.3-7-x86_64.AppImage", "browser_download_url": "https://e/a", "size": 10},
            {"name": "Affinity-on-Linux-3.3.3-7-x86_64.AppImage.sha256", "browser_download_url": "https://e/a.sha256"}])
    assert af.newest(af.DEFAULT, get).sha256 == sha
    assert af.is_newer(got, "3.3.3-6") and not af.is_newer(got, "3.3.3-7")


def test_no_checksum_no_download():
    with pytest.raises(AppImageError, match="SHA-256"):
        af.newest(af.DEFAULT, lambda url: release_json([
            {"name": "Affinity-on-Linux-3.3.3-7-x86_64.AppImage", "browser_download_url": "https://e/a"}]))


def test_download_is_checked_and_never_replaces_a_file(tmp_path):
    body = b"an appimage"
    rel = af.Release("3.3.3-7", "Affinity-on-Linux-3.3.3-7-x86_64.AppImage", "https://e/a", len(body),
                     hashlib.sha256(body).hexdigest())

    def fetch(url, dest, progress, total):
        dest.write_bytes(body)
        return hashlib.sha256(body).hexdigest()
    path = af.download(rel, tmp_path, fetch=fetch)
    assert path.read_bytes() == body and path.stat().st_mode & 0o111
    assert af.download(rel, tmp_path, fetch=lambda *a: pytest.fail("fetched again")) == path

    other = tmp_path / "other"
    other.mkdir()
    (other / rel.name).write_bytes(b"something else")
    with pytest.raises(AppImageError, match="different file"):
        af.download(rel, other, fetch=fetch)
    assert (other / rel.name).read_bytes() == b"something else"

    def wrong(url, dest, progress, total):
        dest.write_bytes(b"tampered")
        return hashlib.sha256(b"tampered").hexdigest()
    with pytest.raises(AppImageError, match="does not match"):
        af.download(rel, tmp_path / "third", fetch=wrong)
    assert list((tmp_path / "third").iterdir()) == []
