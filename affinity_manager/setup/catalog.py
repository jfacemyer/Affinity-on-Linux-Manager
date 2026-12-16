"""What an install is made of: every download, pinned.

catalog.json lists each Wine build the manager offers and each other piece it
puts into a prefix (vkd3d-proton, the loader, the launcher, the WinRT
metadata, winetricks), with its URL, SHA-256 and size. It ships with the
manager release, so a new Wine or loader reaches people as a manager release
that was tested with it -- never as whatever a download page says today.

Every question the user is asked about Wine, every check and every update
notice reads this one table; there is no second list in the code to drift.

A Wine build can be tried before it is published: AFFINITY_MANAGER_TEST_CATALOG
names a JSON file whose "wine" entries are added to the shipped ones, for that
run only. Its entries may point at a file on this computer (file:///...), are
never the recommended build, and cannot replace a shipped one. Everything else
works as for a published build: the download is checked against its SHA-256,
and a prefix moved to it is recognized by its fingerprint once the same
tarball is published under the same id.

A build out for outside testing is marked "testing": true. It is offered like
any other, and the manager says it is for testing wherever it names it (Change
Wine, an update offer, Manager Files). A build under test is never the
recommended one, and every build from a test catalog counts as under test.
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from .. import hostlibs

CATALOG = Path(__file__).with_name("catalog.json")
SCHEMA = 1
TEST_CATALOG = "AFFINITY_MANAGER_TEST_CATALOG"

_SHA = re.compile(r"[0-9a-f]{64}")


class CatalogError(ValueError):
    """catalog.json is malformed. A release must never ship like this."""


@dataclass(frozen=True)
class Artifact:
    kind: str                # "wine", "vkd3d-proton", "loader", ...
    id: str                  # unique within its kind: "11.22-r3", "3.1"
    version: str             # what the user sees
    url: str
    sha256: str              # of the download
    size: int                # of the download, bytes
    top: str = ""            # the archive's single top folder, stripped on unpacking
    files: dict[str, str] = field(default_factory=dict)  # path in the unpacked tree -> sha256
    note: str = ""
    # The piece whose download this one is part of: the launcher comes inside
    # the loader's release ("in": "loader"), sharing its download and its
    # unpacked folder in the store, so the two cannot be pinned apart.
    within: str = ""

    @property
    def file_name(self) -> str:
        return self.url.rsplit("/", 1)[-1]

    @property
    def is_archive(self) -> bool:
        return self.file_name.endswith((".tar.xz", ".tar.gz", ".tar.zst", ".tar"))

    @property
    def is_cab(self) -> bool:
        """A Microsoft cabinet (the Fixed Version WebView2 runtime), unpacked
        with cabextract."""
        return self.file_name.lower().endswith(".cab")


@dataclass(frozen=True)
class WineBuild(Artifact):
    revision: int = 0
    recommended: bool = False
    opencl: str = "works"    # "works", or "off": turned off at launch (it deadlocks)
    testing: bool = False    # out for testing: said wherever the build is named
    glibc: tuple[int, int] = (2, 38)    # the oldest glibc it runs on (R87)
    # A few files' SHA-256, enough to recognize this build in a prefix that
    # holds its own unpacked copy and whose folder name says only "11.22".
    fingerprint: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class FontPackage:
    """One of Microsoft's original core-font installers (queue R12), as
    Microsoft published it: the fonts' license lets them be passed on only
    in that form, unmodified, which is why each is mirrored whole rather
    than repacked. Fetched from our own release mirror first, then from
    where winetricks gets it."""
    file: str                # andale32.exe, ..., IELPKTH.CAB
    sha256: str
    size: int
    mirror: str              # our release copy
    origin: str              # winetricks' source: the corefonts repository, SourceForge
    fonts: tuple[str, ...]   # the .ttf files it holds that the prefix needs, lower case
    verb: str                # winetricks' verb for it, written to winetricks.log

    def artifact(self, url: str) -> Artifact:
        return Artifact(kind="corefonts", id=self.file, version=self.file, url=url,
                        sha256=self.sha256, size=self.size)


@dataclass(frozen=True)
class Catalog:
    wine: tuple[WineBuild, ...]
    pieces: dict[str, Artifact]      # every other kind, one pinned artifact each
    fonts: tuple[FontPackage, ...] = ()
    # The newest Affinity release tested with this manager release. A newer
    # one will probably work, but nobody has looked yet: the manager says so.
    affinity_tested: str = ""

    def untested_affinity(self, version: str | None) -> bool:
        """Whether version is newer than any Affinity tested with this
        manager; False when either is unknown, so nothing is said on a guess."""
        a, b = _affinity_key(version), _affinity_key(self.affinity_tested)
        return bool(a and b) and a > b

    def recommended_wine(self) -> WineBuild:
        return next(w for w in self.wine if w.recommended)

    def wine_by_id(self, build_id: str) -> WineBuild | None:
        return next((w for w in self.wine if w.id == build_id), None)

    def newer_revision(self, build: WineBuild) -> WineBuild | None:
        """The newest offered revision of the same Wine version, if newer."""
        same = [w for w in self.wine if w.version == build.version
                and w.revision > build.revision]
        return max(same, key=lambda w: w.revision) if same else None

    def identify_wine(self, read_sha) -> WineBuild | None:
        """The offered build whose fingerprint files all match, given
        read_sha(relative path) -> sha256 or None."""
        for w in self.wine:
            if w.fingerprint and all(read_sha(p) == s for p, s in w.fingerprint.items()):
                return w
        return None

    def __getitem__(self, kind: str) -> Artifact:
        return self.pieces[kind]


def _require(cond: bool, message: str) -> None:
    if not cond:
        raise CatalogError(message)


def _fields(kind: str, raw: dict, local: bool = False) -> dict:
    """The validated common fields of one entry. A local (test) entry may
    also name a file on this computer."""
    where = f"{kind} {raw.get('id', '?')}"
    for key in ("id", "version", "url", "sha256", "size"):
        _require(key in raw, f"{where}: missing {key}")
    if local:
        _require(raw["url"].startswith(("https://", "file:///")),
                 f"{where}: the URL must be https or file:///")
    else:
        _require(raw["url"].startswith("https://"), f"{where}: the URL must be https")
    _require(bool(_SHA.fullmatch(raw["sha256"])), f"{where}: sha256 is not 64 hex digits")
    _require(isinstance(raw["size"], int) and raw["size"] > 0, f"{where}: size must be a positive integer")
    files = raw.get("files", {})
    for path, sha in files.items():
        _require(bool(_SHA.fullmatch(sha)), f"{where}: bad sha256 for {path}")
        _require(not path.startswith("/") and ".." not in Path(path).parts,
                 f"{where}: {path} must be a relative path inside the archive")
    return {"kind": kind, "id": raw["id"], "version": raw["version"], "url": raw["url"],
            "sha256": raw["sha256"], "size": raw["size"], "top": raw.get("top", ""),
            "files": dict(files), "note": raw.get("note", "")}


def _wine(raw: dict, local: bool = False) -> WineBuild:
    fingerprint = raw.get("fingerprint", {})
    for path, sha in fingerprint.items():
        _require(bool(_SHA.fullmatch(sha)), f"wine {raw.get('id')}: bad fingerprint for {path}")
    _require(raw.get("opencl", "works") in ("works", "off"),
             f"wine {raw.get('id')}: opencl must be 'works' or 'off'")
    testing = local or bool(raw.get("testing"))
    try:
        glibc = hostlibs.parse_glibc(str(raw.get("glibc", "2.38")))
    except ValueError:
        raise CatalogError(f"wine {raw.get('id')}: glibc must be a version like \"2.35\"") from None
    _require(not (testing and raw.get("recommended")),
             f"wine {raw.get('id')}: a build under test is never the recommended one")
    return WineBuild(**_fields("wine", raw, local), revision=int(raw.get("revision", 0)),
                     recommended=bool(raw.get("recommended")),
                     opencl=raw.get("opencl", "works"),
                     testing=testing, glibc=glibc,
                     fingerprint=dict(fingerprint))


def _fonts(raw: dict) -> tuple[FontPackage, ...]:
    if not raw:
        return ()
    mirror = raw.get("mirror", "")
    _require(mirror.startswith("https://") and mirror.endswith("/"),
             "corefonts: the mirror must be an https folder URL ending in /")
    out = []
    for pkg in raw.get("packages", []):
        where = f"corefonts {pkg.get('file', '?')}"
        for key in ("file", "sha256", "size", "origin", "fonts", "verb"):
            _require(key in pkg, f"{where}: missing {key}")
        _require(bool(_SHA.fullmatch(pkg["sha256"])), f"{where}: sha256 is not 64 hex digits")
        _require(isinstance(pkg["size"], int) and pkg["size"] > 0, f"{where}: size must be a positive integer")
        _require(pkg["origin"].startswith("https://"), f"{where}: the origin must be https")
        _require("/" not in pkg["file"], f"{where}: file must be a plain name")
        _require(bool(pkg["fonts"]), f"{where}: names no fonts")
        out.append(FontPackage(file=pkg["file"], sha256=pkg["sha256"], size=pkg["size"],
                               mirror=mirror + pkg["file"], origin=pkg["origin"],
                               fonts=tuple(f.lower() for f in pkg["fonts"]), verb=pkg["verb"]))
    return tuple(out)


def _affinity_key(text: str | None) -> tuple[int, ...]:
    if not text or not re.fullmatch(r"\d+(?:\.\d+){1,3}", text):
        return ()
    return tuple(int(n) for n in text.split("."))


def parse(data: dict) -> Catalog:
    _require(data.get("schema") == SCHEMA, f"catalog schema {data.get('schema')!r}, expected {SCHEMA}")
    builds = [_wine(raw) for raw in data.get("wine", [])]
    _require(bool(builds), "no Wine builds")
    _require(sum(w.recommended for w in builds) == 1, "exactly one Wine build must be recommended")
    ids = [w.id for w in builds]
    _require(len(ids) == len(set(ids)), "duplicate Wine build ids")
    raw_pieces = data.get("pieces", {})
    pieces: dict[str, Artifact] = {}
    for kind, raw in raw_pieces.items():
        if "in" not in raw:
            pieces[kind] = Artifact(**_fields(kind, raw))
            continue
        host = raw_pieces.get(raw["in"])
        _require(isinstance(host, dict) and "in" not in host,
                 f"{kind}: 'in' must name another piece of the catalog")
        _require(bool(raw.get("files")), f"{kind}: a piece inside {raw['in']} must name its files")
        merged = {k: host[k] for k in ("id", "version", "url", "sha256", "size", "top") if k in host}
        merged.update(files=raw["files"], note=raw.get("note", ""))
        pieces[kind] = Artifact(**_fields(kind, merged), within=raw["in"])
    tested = data.get("affinity_tested", "")
    _require(tested == "" or bool(_affinity_key(tested)),
             f"affinity_tested {tested!r} is not an Affinity version like 3.3.4.5118")
    return Catalog(wine=tuple(builds), pieces=pieces, fonts=_fonts(data.get("corefonts", {})),
                   affinity_tested=tested)


def with_test_builds(cat: Catalog, data: dict) -> Catalog:
    """cat with a test catalog's Wine builds added (see the module's note)."""
    _require(data.get("schema") == SCHEMA,
             f"test catalog schema {data.get('schema')!r}, expected {SCHEMA}")
    _require(set(data) <= {"schema", "wine"}, "a test catalog can only add Wine builds")
    shipped = {w.id for w in cat.wine}
    added: list[WineBuild] = []
    for raw in data.get("wine", []):
        _require(not raw.get("recommended"),
                 f"test wine {raw.get('id')}: a test build is never the recommended one")
        build = _wine(raw, local=True)
        if build.id in shipped:
            # Released since it was tested: the published build is the one
            # to use, and the rest of the test catalog still loads (O12).
            logging.getLogger(__name__).info(
                "test wine %s is in the catalog now; the published build is used", build.id)
            continue
        _require(all(build.id != w.id for w in added),
                 f"test wine {build.id}: that id is twice in the test catalog")
        added.append(build)
    return Catalog(wine=cat.wine + tuple(added), pieces=cat.pieces, fonts=cat.fonts,
                   affinity_tested=cat.affinity_tested)


def load(path: Path = CATALOG, environ=None) -> Catalog:
    """The catalog, plus the test catalog AFFINITY_MANAGER_TEST_CATALOG names
    when this is the shipped one."""
    cat = parse(json.loads(path.read_text(encoding="utf-8")))
    extra = (os.environ if environ is None else environ).get(TEST_CATALOG, "").strip()
    if extra and path == CATALOG:
        test = Path(extra).expanduser()
        try:
            data = json.loads(test.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise CatalogError(f"{TEST_CATALOG} {test}: {exc}") from exc
        try:
            cat = with_test_builds(cat, data if isinstance(data, dict) else {})
        except CatalogError as exc:
            raise CatalogError(f"{TEST_CATALOG} {test}: {exc}") from exc
    return cat
