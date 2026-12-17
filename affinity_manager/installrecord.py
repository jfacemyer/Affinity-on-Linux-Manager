"""Windows Installer's record of Affinity in a prefix (R89).

Serif's setup installs Affinity as an MSI package, and Windows Installer
records the product in the prefix: what Serif's setup reads to decide whether
to offer Install, Update, or Repair and Uninstall. Each Affinity release is a
new product with its own product code under one upgrade code, so an update
removes the old product's record and writes the new one's. Measured with
3.3.3.5004 -> 3.3.4.5118 (2026-12-17), everything in system.reg:

  Software\\Classes\\Installer\\Products\\<packed product>          and subkeys
  Software\\Classes\\Installer\\Features\\<packed product>
  Software\\Classes\\Installer\\UpgradeCodes\\<packed upgrade>       a value named
  Software\\Microsoft\\Windows\\CurrentVersion\\Installer\\UpgradeCodes\\<...>   by the product
  Software\\Microsoft\\Windows\\CurrentVersion\\Installer\\UserData\\S-1-5-18\\
      Products\\<packed product>\\Features, \\InstallProperties
      Components\\<packed component>                                a value named by the product
  Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\{product code}

and two things in C:\\windows\\Installer: the cached package InstallProperties
names as LocalPackage (the whole MSI, about 1 GB: msiexec needs it to remove
the product when the next update replaces it), and a folder named by the
product code holding the icon the Uninstall entry shows.

Restoring Affinity's folder from a backup without this record left the newer
release registered over the older files, and the next setup offered Repair or
Uninstall instead of Update. So a Program-level backup carries the record
(capture()) and a restore puts it back (restore()): the newer product's keys,
values and files out, the saved ones in. Only those: nothing else in the
registry is touched, so a Wine change or anything else since the backup
stays. Like every registry edit here, only with Wine stopped in the prefix.
"""

from __future__ import annotations

import functools
import json
import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from . import regfile

PRODUCT_NAME = "Affinity"
FOLDER = "installer"            # in the backup
RECORD = "record.json"
FILES = "files"
FORMAT = 1

CLASSES_PRODUCTS = r"Software\\Classes\\Installer\\Products"


def _key_pattern(readable: str) -> str:
    """A regex for a key as the file writes it (backslashes doubled), from
    one written with single backslashes; '*' stands for one key name."""
    parts = [r"[^\\]+" if part == "*" else re.escape(part) for part in readable.split("\\")]
    return r"\\\\".join(parts)


_MSI = r"Software\\\\(?:Wow6432Node\\\\)?" + _key_pattern(r"Microsoft\Windows\CurrentVersion")
# Keys whose values may be named by a packed product code: UpgradeCodes and
# Components, in both trees.
_VALUE_HOLDERS = re.compile("(?:" + _key_pattern(r"Software\Classes\Installer") + "|"
                            + _MSI + r"\\\\Installer)\\\\", re.IGNORECASE)


class RecordError(RuntimeError):
    pass


def packed(guid: str) -> str:
    """Windows Installer's packed form of a GUID: '{FB0E36A2-C55C-4A91-886A-
    B7688D535781}' -> '2A63E0BFC55C19A488A67B86D8357518'."""
    hexes = guid.strip("{}").replace("-", "").upper()
    if not re.fullmatch(r"[0-9A-F]{32}", hexes):
        raise ValueError(f"not a GUID: {guid}")
    swapped = "".join(hexes[i + 1] + hexes[i] for i in range(16, 32, 2))
    return hexes[7::-1] + hexes[11:7:-1] + hexes[15:11:-1] + swapped


def unpacked(code: str) -> str:
    """The GUID a packed code stands for (packing is its own inverse)."""
    p = packed(code)
    return "{" + f"{p[:8]}-{p[8:12]}-{p[12:16]}-{p[16:20]}-{p[20:]}" + "}"


@functools.lru_cache(maxsize=32)
def _whole_key_patterns(code: str) -> tuple[re.Pattern, ...]:
    guid = re.escape(unpacked(code))
    return tuple(re.compile(p + r"(?:\\\\.*)?$", re.IGNORECASE) for p in (
        _key_pattern(r"Software\Classes\Installer") + r"\\\\(?:Products|Features)\\\\" + code,
        _MSI + r"\\\\" + _key_pattern(r"Installer\UserData\*\Products") + r"\\\\" + code,
        _MSI + r"\\\\Uninstall\\\\" + guid,
    ))


def _owns_key(key: str, code: str) -> bool:
    return any(p.match(key) for p in _whole_key_patterns(code))


def _string(entry: str) -> str | None:
    data = entry.split("=", 1)[1].strip() if "=" in entry else ""
    if data.startswith('"') and data.endswith('"'):
        return regfile.unescape(data[1:-1])
    return None


def products(text: regfile.RegText) -> list[str]:
    """The packed codes of the Affinity products Windows Installer has."""
    out = []
    prefix = CLASSES_PRODUCTS.lower() + "\\\\"
    for s in text.sections:
        rest = s.key[len(prefix):] if s.key.lower().startswith(prefix) else ""
        if not re.fullmatch(r"[0-9A-Fa-f]{32}", rest):
            continue
        name = s.entries().get('"ProductName"')
        if name is not None and _string(name) == PRODUCT_NAME:
            out.append(rest.upper())
    return out


def _version(text: regfile.RegText, code: str) -> str:
    key = r"Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\" + unpacked(code)
    s = text.find(key)
    entry = s.entries().get('"DisplayVersion"') if s else None
    return (_string(entry) if entry else None) or ""


def registered_versions(prefix) -> list[str]:
    """The Affinity versions Windows Installer lists in the prefix."""
    path = Path(prefix) / "system.reg"
    if not path.is_file():
        return []
    text = regfile.read_text(path)
    return [v for v in (_version(text, c) for c in products(text)) if v]


def _windows_file(prefix: Path, windows_path: str) -> Path | None:
    """A C:\\windows\\Installer path in the prefix; None for anything else."""
    m = re.fullmatch(r"(?i)c:\\windows\\installer\\([^\\/]+)", windows_path.strip())
    if not m or m.group(1) in (".", ".."):
        return None
    return Path(prefix) / "drive_c" / "windows" / "Installer" / m.group(1)


def _installer_dir(prefix: Path) -> Path:
    return Path(prefix) / "drive_c" / "windows" / "Installer"


def _product_files(prefix: Path, text: regfile.RegText, code: str) -> list[Path]:
    """The cached package and the product's icon folder, where they are."""
    out = []
    for s in text.sections:
        if _owns_key(s.key, code) and s.key.lower().endswith("\\\\installproperties"):
            entry = s.entries().get('"LocalPackage"')
            where = _windows_file(prefix, _string(entry) or "") if entry else None
            if where is not None and where.suffix.lower() == ".msi" and where.is_file():
                out.append(where)
    icons = _installer_dir(prefix) / unpacked(code)
    if icons.is_dir():
        out.append(icons)
    return out


@dataclass
class Record:
    """What capture() saved: per product its sections and named values."""
    products: list[dict] = field(default_factory=list)
    sections: list[list] = field(default_factory=list)  # [key, header, [body lines]]
    values: list[list] = field(default_factory=list)    # [key, header, name, entry]
    files: list[str] = field(default_factory=list)      # names in windows/Installer

    @property
    def versions(self) -> list[str]:
        return [p.get("version", "") for p in self.products if p.get("version")]


def _link_or_copy(src: Path, dst: Path) -> None:
    """A hard link when both are on one filesystem (a cached package is about
    1 GB and is never changed in place), a copy otherwise."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.is_dir():
        shutil.copytree(src, dst, symlinks=True, copy_function=_link_or_copy_file)
    else:
        _link_or_copy_file(src, dst)


def _link_or_copy_file(src, dst) -> None:
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def files_size(prefix) -> int:
    """About what capture() would copy, when it cannot link."""
    path = Path(prefix) / "system.reg"
    if not path.is_file():
        return 0
    text = regfile.read_text(path)
    total = 0
    for code in products(text):
        for f in _product_files(Path(prefix), text, code):
            if f.is_dir():
                total += sum(p.stat().st_size for p in f.rglob("*") if p.is_file())
            else:
                total += f.stat().st_size
    return total


def capture(prefix, into: Path) -> Record | None:
    """Save Affinity's installer record from the prefix into a backup's
    folder. None when Windows Installer lists no Affinity (an install from
    the MSI package by hand, say): nothing to save, and nothing to restore."""
    prefix = Path(prefix)
    path = prefix / "system.reg"
    if not path.is_file():
        return None
    text = regfile.read_text(path)
    codes = products(text)
    if not codes:
        return None
    rec = Record()
    for code in codes:
        rec.products.append({"code": code, "guid": unpacked(code),
                             "version": _version(text, code)})
        for s in text.sections:
            if _owns_key(s.key, code):
                rec.sections.append([s.key, s.header, list(s.body)])
            elif _VALUE_HOLDERS.match(s.key):
                entry = s.entries().get(f'"{code}"')
                if entry is not None:
                    rec.values.append([s.key, s.header, f'"{code}"', entry])
    into = Path(into)
    (into / FILES).mkdir(parents=True, exist_ok=True)
    for code in codes:
        for f in _product_files(prefix, text, code):
            _link_or_copy(f, into / FILES / f.name)
            rec.files.append(f.name)
    (into / RECORD).write_text(json.dumps({"format": FORMAT, **rec.__dict__}, indent=1) + "\n")
    return rec


def read(folder: Path) -> Record | None:
    try:
        data = json.loads((Path(folder) / RECORD).read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        return None
    return Record(data.get("products") or [], data.get("sections") or [],
                  data.get("values") or [], data.get("files") or [])


def restore(prefix, folder: Path) -> list[str]:
    """Put a saved record back: every Affinity product registered now that
    the record does not have is removed (its keys, its values, its cached
    package and icon folder), and the saved keys, values and files go in.
    One write of system.reg; the caller has Wine stopped in the prefix."""
    prefix = Path(prefix)
    rec = read(folder)
    if rec is None:
        raise RecordError(f"{Path(folder) / RECORD} cannot be read")
    path = prefix / "system.reg"
    text = regfile.read_text(path)
    saved = {p["code"] for p in rec.products}
    now = products(text)
    notes = []

    leaving = [c for c in now if c not in saved]
    gone_files = [f for c in leaving for f in _product_files(prefix, text, c)]
    dropped = [_version(text, c) or unpacked(c) for c in leaving]
    names = [f'"{c}"' for c in [*leaving, *saved]]
    emptied = set()
    for s in text.sections:
        # A component or upgrade code key that only this product used goes
        # with it, as msiexec removes it.
        if _VALUE_HOLDERS.match(s.key) and s.drop_values(names) and not s.entries():
            emptied.add(s.key)
    text.sections = [s for s in text.sections if s.key not in emptied
                     and not any(_owns_key(s.key, c) for c in [*leaving, *saved])]
    for key, header, body in rec.sections:
        text.sections.append(regfile.Section(key, header, list(body)))
    for key, header, name, entry in rec.values:
        text.ensure(key, header).put_value(name, entry)

    held = Path(folder) / FILES
    put = []
    for name in rec.files:
        src, dst = held / name, _installer_dir(prefix) / name
        if not (src.exists() and _windows_file(prefix, "C:\\windows\\Installer\\" + name)):
            continue
        if not dst.exists():
            _link_or_copy(src, dst)
        put.append(name)
    text.write(path)
    for f in gone_files:
        if f.is_dir():
            shutil.rmtree(f, ignore_errors=True)
        else:
            f.unlink(missing_ok=True)
    if dropped:
        notes.append("Windows Installer no longer lists Affinity " + ", ".join(dropped))
    notes.append("Windows Installer lists Affinity " + (", ".join(rec.versions) or "as before")
                 + " again, so Affinity's setup offers to update it")
    return notes
