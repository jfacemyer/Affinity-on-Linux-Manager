"""Affinity's menu icon, taken from the user's own Affinity.exe (R25).

The old installer downloaded an icon; the manager ships none, because the
artwork is Serif's. On a machine that never ran the old installer the menu
entries had no icon. The installed Affinity.exe carries Serif's icon among its
resources, so it is read from there: nothing is shipped or downloaded.

Pure Python, reading the PE resource table: no wrestool, no Wine. Only the
PNG-compressed images of the icon group are taken (every icon since Windows
Vista has one at 256 pixels); a group with none gives no icon.
"""
from __future__ import annotations

import struct
from pathlib import Path

from . import probe

ICON_NAME = "Affinity"
RT_ICON = 3
RT_GROUP_ICON = 14
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


class _Pe:
    def __init__(self, data: bytes):
        self.data = data
        if data[:2] != b"MZ":
            raise ValueError("not a Windows program")
        pe = struct.unpack_from("<I", data, 0x3C)[0]
        if data[pe:pe + 4] != b"PE\0\0":
            raise ValueError("not a PE file")
        sections, opt_size = struct.unpack_from("<H12xH", data, pe + 6)
        opt = pe + 24
        magic = struct.unpack_from("<H", data, opt)[0]
        dirs = opt + (112 if magic == 0x20B else 96)
        self.rsrc_rva = struct.unpack_from("<I", data, dirs + 2 * 8)[0]
        self.sections = []
        table = opt + opt_size
        for i in range(sections):
            vsize, va, rsize, raw = struct.unpack_from("<IIII", data, table + i * 40 + 8)
            self.sections.append((va, max(vsize, rsize), raw))
        if not self.rsrc_rva:
            raise ValueError("no resources")
        self.rsrc = self.offset(self.rsrc_rva)

    def offset(self, rva: int) -> int:
        for va, size, raw in self.sections:
            if va <= rva < va + size:
                return rva - va + raw
        raise ValueError("address outside every section")

    def entries(self, table: int) -> list[tuple[int | None, int, bool]]:
        """(id or None for a named entry, offset, is a directory)."""
        named, ids = struct.unpack_from("<HH", self.data, self.rsrc + table + 12)
        out = []
        for i in range(named + ids):
            name, target = struct.unpack_from("<II", self.data, self.rsrc + table + 16 + i * 8)
            out.append((None if name & 0x80000000 else name, target & 0x7FFFFFFF,
                        bool(target & 0x80000000)))
        return out

    def leaf(self, offset: int, is_dir: bool) -> bytes:
        """The data under a resource entry: its first language."""
        while is_dir:
            subs = self.entries(offset)
            if not subs:
                raise ValueError("empty resource directory")
            _id, offset, is_dir = subs[0]
        rva, size = struct.unpack_from("<II", self.data, self.rsrc + offset)
        start = self.offset(rva)
        return self.data[start:start + size]

    def of_type(self, kind: int) -> list[tuple[int | None, int, bool]]:
        for rid, offset, is_dir in self.entries(0):
            if rid == kind and is_dir:
                return self.entries(offset)
        return []


def largest_png(exe: Path) -> tuple[int, bytes] | None:
    """(size in pixels, PNG) of the largest PNG image in the program's first
    icon group, or None."""
    pe = _Pe(Path(exe).read_bytes())
    icons = {rid: (off, d) for rid, off, d in pe.of_type(RT_ICON) if rid is not None}
    groups = pe.of_type(RT_GROUP_ICON)
    if not groups:
        return None
    _gid, off, is_dir = groups[0]
    group = pe.leaf(off, is_dir)
    count = struct.unpack_from("<H", group, 4)[0]
    best: tuple[int, bytes] | None = None
    for i in range(count):
        width, height, *_rest, icon_id = struct.unpack_from("<BBBBHHIH", group, 6 + i * 14)
        size = max(width or 256, height or 256)
        if icon_id not in icons:
            continue
        image = pe.leaf(*icons[icon_id])
        if image.startswith(PNG_MAGIC) and (best is None or size > best[0]):
            best = (size, image)
    return best


def icons_dir() -> Path:
    return Path.home() / ".local" / "share" / "icons" / "hicolor"


def install_from(prefix, *, root: Path | None = None) -> str | None:
    """Lay Affinity's icon from this prefix's Affinity.exe into the user's
    icon theme as "Affinity", unless one is there already. The icon name, or
    None when the program is missing or has no PNG icon."""
    target_root = root or icons_dir()
    if any(target_root.glob(f"*/apps/{ICON_NAME}.png")):
        return ICON_NAME
    exe = probe.affinity_dir(Path(prefix).expanduser()) / "Affinity.exe"
    if not exe.is_file():
        return None
    try:
        found = largest_png(exe)
    except (OSError, ValueError, struct.error):
        return None
    if found is None:
        return None
    size, png = found
    dest = target_root / f"{size}x{size}" / "apps" / f"{ICON_NAME}.png"
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    part.write_bytes(png)
    part.replace(dest)
    return ICON_NAME
