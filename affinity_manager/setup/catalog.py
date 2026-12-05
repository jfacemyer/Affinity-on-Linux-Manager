"""What an install is made of: every download, pinned.

catalog.json lists each Wine build the manager offers and each other piece it
puts into a prefix (vkd3d-proton, the loader, the launcher, the WinRT
metadata, winetricks), with its URL, SHA-256 and size. It ships with the
manager release, so a new Wine or loader reaches people as a manager release
that was tested with it -- never as whatever a download page says today.

Every question the user is asked about Wine, every check and every update
notice reads this one table; there is no second list in the code to drift.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

CATALOG = Path(__file__).with_name("catalog.json")
SCHEMA = 1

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


@dataclass(frozen=True)
class WineBuild(Artifact):
    revision: int = 0
    recommended: bool = False
    opencl: str = "works"    # "works", or "off": turned off at launch (it deadlocks)
    # A few files' SHA-256, enough to recognize this build in a prefix that
    # holds its own unpacked copy and whose folder name says only "11.22".
    fingerprint: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Catalog:
    wine: tuple[WineBuild, ...]
    pieces: dict[str, Artifact]      # every other kind, one pinned artifact each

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


def _fields(kind: str, raw: dict) -> dict:
    """The validated common fields of one entry."""
    where = f"{kind} {raw.get('id', '?')}"
    for key in ("id", "version", "url", "sha256", "size"):
        _require(key in raw, f"{where}: missing {key}")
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


def parse(data: dict) -> Catalog:
    _require(data.get("schema") == SCHEMA, f"catalog schema {data.get('schema')!r}, expected {SCHEMA}")
    builds: list[WineBuild] = []
    for raw in data.get("wine", []):
        fingerprint = raw.get("fingerprint", {})
        for path, sha in fingerprint.items():
            _require(bool(_SHA.fullmatch(sha)), f"wine {raw.get('id')}: bad fingerprint for {path}")
        _require(raw.get("opencl", "works") in ("works", "off"),
                 f"wine {raw.get('id')}: opencl must be 'works' or 'off'")
        builds.append(WineBuild(**_fields("wine", raw), revision=int(raw.get("revision", 0)),
                                recommended=bool(raw.get("recommended")),
                                opencl=raw.get("opencl", "works"),
                                fingerprint=dict(fingerprint)))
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
    return Catalog(wine=tuple(builds), pieces=pieces)


def load(path: Path = CATALOG) -> Catalog:
    return parse(json.loads(path.read_text(encoding="utf-8")))
