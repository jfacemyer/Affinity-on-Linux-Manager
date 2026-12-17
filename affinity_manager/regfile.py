"""Reading and adding values in Wine's registry files, with Wine not running.

Wine keeps the registry in three text files in the prefix -- system.reg,
user.reg, userdef.reg -- and rewrites them from memory when the wineserver
exits. So these functions are only for a prefix nobody is running: an edit
made under a live wineserver is silently overwritten when it stops.

Deliberately small. It reads one key's values, adds values that are missing,
and sets values the manager owns. add_values never changes a value: carrying
font registrations into a prefix that lacks them, "fill in what is missing"
is the only rule that cannot break a registration the destination already
has. set_values is for settings whose right value is the manager's to say
(the d3d12 overrides), where a different value is the fault. Nothing here
removes a value.

The files are read as Latin-1, which maps every byte to one character and
back, so whatever Wine wrote -- its \\x escapes, or bytes from an older Wine --
survives a round trip unchanged.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from pathlib import Path

# As the key is written in the file: backslashes doubled.
FONTS_KEY = r"Software\\Microsoft\\Windows NT\\CurrentVersion\\Fonts"
# The other 64-bit Fonts key: the old installer's repair registered every
# font in both, and in user.reg the fonts other Wines registered by path.
FONTS_KEY_WIN = r"Software\\Microsoft\\Windows\\CurrentVersion\\Fonts"
FONT_KEYS_64 = (FONTS_KEY, FONTS_KEY_WIN)
EXTERNAL_FONTS_KEY = r"Software\\Wine\\Fonts\\External Fonts"
FONT_FILE_SUFFIXES = (".ttf", ".otf")

ENCODING = "latin-1"


def escape(text: str) -> str:
    """String data as Wine writes it: backslash and quote escaped, and
    everything outside printable ASCII as \\xNNNN (UTF-16 code units, four
    hex digits, which Wine's reader takes at most). Written as Latin-1, an
    accented path was read back by Wine as UTF-8 and mangled at its next
    save, and Cyrillic or CJK raised UnicodeEncodeError (R75)."""
    out = []
    for ch in text:
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif " " <= ch <= "~":
            out.append(ch)
        else:
            data = ch.encode("utf-16-le")
            for i in range(0, len(data), 2):
                out.append(f"\\x{int.from_bytes(data[i:i + 2], 'little'):04x}")
    return "".join(out)


def unescape(data: str) -> str:
    """The reverse of escape(), for the escapes Wine writes: \\\\, \\", \\n,
    \\t, \\r, \\0 and \\x with up to four hex digits."""
    units: list[int] = []
    i = 0
    while i < len(data):
        c = data[i]
        if c == "\\" and i + 1 < len(data):
            n = data[i + 1]
            if n == "x":
                j = i + 2
                while j < len(data) and j < i + 6 and data[j] in "0123456789abcdefABCDEF":
                    j += 1
                if j > i + 2:
                    units.append(int(data[i + 2:j], 16))
                    i = j
                    continue
            units.append(ord({"n": "\n", "t": "\t", "r": "\r", "0": "\0"}.get(n, n)))
            i += 2
            continue
        units.append(ord(c))
        i += 1
    raw = b"".join(u.to_bytes(2, "little") for u in units if u <= 0xFFFF)
    return raw.decode("utf-16-le", errors="replace")


def _lines(path: Path) -> list[str]:
    return Path(path).read_text(encoding=ENCODING).splitlines(keepends=True)


def _is_header(line: str) -> bool:
    return line.startswith("[")


def _header_key(line: str) -> str:
    """The key in a section header: '[A\\\\B] 1792441856' -> 'A\\\\B'."""
    end = line.find("]")
    return line[1:end] if end > 0 else ""


def _value_name(line: str) -> str | None:
    """The name of the value a line starts, as written (quoted), or None.

    '"Arial (TrueType)"="arial.ttf"' -> '"Arial (TrueType)"'. '@=' is the
    default value. A quote inside a name is escaped as \\", and a backslash
    as \\\\, so the closing quote is the first one not escaped."""
    if line.startswith("@="):
        return "@"
    if not line.startswith('"'):
        return None
    i = 1
    while i < len(line):
        c = line[i]
        if c == "\\":
            i += 2
            continue
        if c == '"':
            return line[: i + 1] if line[i + 1: i + 2] == "=" else None
        i += 1
    return None


def _section(lines: list[str], key: str) -> tuple[int, int] | None:
    """(first line after the header, end) of a key's section, or None."""
    wanted = key.lower()
    for i, line in enumerate(lines):
        if _is_header(line) and _header_key(line).lower() == wanted:
            j = i + 1
            while j < len(lines) and not _is_header(lines[j]):
                j += 1
            return i + 1, j
    return None


def read_values(path, key: str) -> dict[str, str]:
    """{name as written: the whole entry as written} for one key.

    The entry is kept as text -- including continuation lines, for a hex value
    long enough that Wine wrapped it -- so add_values can write it back
    exactly. Empty when the file or the key is missing."""
    try:
        lines = _lines(Path(path))
    except OSError:
        return {}
    span = _section(lines, key)
    if span is None:
        return {}
    out: dict[str, str] = {}
    i, end = span
    while i < end:
        line = lines[i]
        name = _value_name(line)
        if name is None:
            i += 1
            continue
        entry = [line]
        while entry[-1].rstrip("\r\n").endswith("\\") and i + 1 < end:
            i += 1
            entry.append(lines[i])
        text = "".join(entry)
        if not text.endswith("\n"):
            text += "\n"
        out[name] = text
        i += 1
    return out


def add_values(path, key: str, entries: dict[str, str]) -> list[str]:
    """Add each entry whose name the key does not have yet. Returns the names
    added. Existing values are never touched.

    The key's section is created at the end of the file if it is missing.
    Written to a temporary file and renamed over the original, so an
    interrupted write leaves the old file whole."""
    path = Path(path)
    lines = _lines(path)
    have = {n.lower() for n in read_values(path, key)}
    new = {n: e for n, e in entries.items() if n.lower() not in have}
    if not new:
        return []
    block = [e if e.endswith("\n") else e + "\n" for e in new.values()]
    span = _section(lines, key)
    if span is None:
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        if lines and lines[-1].strip():
            lines.append("\n")
        lines.append(f"[{key}] {int(time.time())}\n")
        lines.extend(block)
    else:
        start, end = span
        # After the section's last non-blank line, so the blank line Wine
        # puts between sections stays between them.
        at = end
        while at > start and not lines[at - 1].strip():
            at -= 1
        lines[at:at] = block
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text("".join(lines), encoding=ENCODING)
    try:
        os.chmod(tmp, path.stat().st_mode & 0o7777)
    except OSError:
        pass
    tmp.replace(path)
    return list(new)


def set_values(path, key: str, entries: dict[str, str]) -> list[str]:
    """Make each entry's value what it says, replacing a value of the same
    name (case-insensitive, as Wine compares) or adding it. Returns the names
    changed or added; a value that already reads exactly so is left alone.

    For the settings the manager owns -- the d3d12 overrides, say -- where the
    right value is known and a different one is the fault. add_values stays
    the tool for carrying someone else's values across. Same atomic write."""
    path = Path(path)
    have = read_values(path, key)
    lower = {n.lower(): n for n in have}
    changed = [n for n, e in entries.items()
               if have.get(lower.get(n.lower(), ""), "").rstrip("\r\n") != e.rstrip("\r\n")]
    replace = {lower[n.lower()]: entries[n] for n in changed if n.lower() in lower}
    if replace:
        lines = _lines(path)
        span = _section(lines, key)
        assert span is not None             # have is non-empty, so the key is there
        start, end = span
        out = lines[:start]
        i = start
        while i < end:
            name = _value_name(lines[i])
            if name in replace:
                entry = replace.pop(name)
                out.append(entry if entry.endswith("\n") else entry + "\n")
                while lines[i].rstrip("\r\n").endswith("\\") and i + 1 < end:
                    i += 1                      # the old value's continuation lines
            else:
                out.append(lines[i])
            i += 1
        out.extend(lines[end:])
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text("".join(out), encoding=ENCODING)
        try:
            os.chmod(tmp, path.stat().st_mode & 0o7777)
        except OSError:
            pass
        tmp.replace(path)
    add_values(path, key, {n: entries[n] for n in changed if n.lower() not in lower})
    return changed


def remove_values(path, key: str, names) -> list[str]:
    """Remove the named values from a key (case-insensitive, as Wine
    compares; quoted or not), continuation lines and all. Returns the names removed, as
    written in the file. Same atomic write; nothing is written when none of
    them is there."""
    path = Path(path)
    have = read_values(path, key)
    wanted = {n.strip('"').lower() for n in names}
    gone = [n for n in have if n.strip('"').lower() in wanted]
    if not gone:
        return []
    lines = _lines(path)
    span = _section(lines, key)
    assert span is not None
    start, end = span
    out = lines[:start]
    i = start
    while i < end:
        name = _value_name(lines[i])
        if name in gone:
            while lines[i].rstrip("\r\n").endswith("\\") and i + 1 < end:
                i += 1
        else:
            out.append(lines[i])
        i += 1
    out.extend(lines[end:])
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text("".join(out), encoding=ENCODING)
    try:
        os.chmod(tmp, path.stat().st_mode & 0o7777)
    except OSError:
        pass
    tmp.replace(path)
    return gone


# ── whole keys ───────────────────────────────────────────────────────────────

@dataclass
class Section:
    """One key's section as written: its header line, then its lines (values,
    their continuation lines, Wine's #time comments, the blank line after)."""
    key: str                # as written, backslashes doubled
    header: str
    body: list[str] = field(default_factory=list)

    def entries(self) -> dict[str, str]:
        """{name as written: the whole entry}, as read_values gives them."""
        out: dict[str, str] = {}
        i = 0
        while i < len(self.body):
            name = _value_name(self.body[i])
            if name is None:
                i += 1
                continue
            j = i
            while self.body[j].rstrip("\r\n").endswith("\\") and j + 1 < len(self.body):
                j += 1
            text = "".join(self.body[i:j + 1])
            out[name] = text if text.endswith("\n") else text + "\n"
            i = j + 1
        return out

    def drop_values(self, names) -> list[str]:
        """Remove the named values (as written, case-insensitive). Returns
        the names removed."""
        wanted = {n.lower() for n in names}
        out, gone, i = [], [], 0
        while i < len(self.body):
            name = _value_name(self.body[i])
            if name is not None and name.lower() in wanted:
                gone.append(name)
                while self.body[i].rstrip("\r\n").endswith("\\") and i + 1 < len(self.body):
                    i += 1
            else:
                out.append(self.body[i])
            i += 1
        self.body = out
        return gone

    def put_value(self, name: str, entry: str) -> None:
        """Set one value to the entry given, replacing one of the same name."""
        self.drop_values([name])
        at = len(self.body)
        while at > 0 and not self.body[at - 1].strip():
            at -= 1
        self.body[at:at] = [entry if entry.endswith("\n") else entry + "\n"]

    def lines(self, last: bool = False) -> list[str]:
        """Header and body, with the blank line Wine puts between sections
        (the file's last section has none)."""
        body = list(self.body)
        if not last and (not body or body[-1].strip()):
            body.append("\n")
        return [self.header, *body]


@dataclass
class RegText:
    """A whole registry file as sections, for edits that touch many keys at
    once and must land in one write: Windows Installer's record of a product
    spans dozens of keys (installrecord.py)."""
    preamble: list[str]
    sections: list[Section]

    def find(self, key: str) -> Section | None:
        wanted = key.lower()
        return next((s for s in self.sections if s.key.lower() == wanted), None)

    def ensure(self, key: str, header: str | None = None) -> Section:
        found = self.find(key)
        if found is None:
            found = Section(key, header or f"[{key}] {int(time.time())}\n")
            self.sections.append(found)
        return found

    def write(self, path) -> None:
        """Atomically, as every edit here: a temporary file renamed over the
        original, so an interrupted write leaves the old file whole."""
        path = Path(path)
        n = len(self.sections)
        text = "".join(self.preamble) + "".join(
            "".join(s.lines(last=i == n - 1)) for i, s in enumerate(self.sections))
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(text, encoding=ENCODING)
        try:
            os.chmod(tmp, path.stat().st_mode & 0o7777)
        except OSError:
            pass
        tmp.replace(path)


def read_text(path) -> RegText:
    """The file split into its sections, every line kept as written."""
    lines = _lines(Path(path))
    preamble: list[str] = []
    sections: list[Section] = []
    for line in lines:
        if _is_header(line):
            sections.append(Section(_header_key(line),
                                    line if line.endswith("\n") else line + "\n"))
        elif sections:
            sections[-1].body.append(line)
        else:
            preamble.append(line)
    if sections and sections[-1].body and not sections[-1].body[-1].endswith("\n"):
        sections[-1].body[-1] += "\n"
    return RegText(preamble, sections)


# ── font registrations ───────────────────────────────────────────────────────

FONT_FILES = ("system.reg", "user.reg")


def font_registrations(prefix) -> dict[str, dict[str, str]]:
    """{"system.reg": {...}, "user.reg": {...}}: the Fonts key in each."""
    root = Path(prefix)
    return {name: read_values(root / name, FONTS_KEY) for name in FONT_FILES}


def _string_data(entry: str) -> str | None:
    """The data of a string value, unescaped: '"A"="Z:\\\\x.ttf"' -> 'Z:\\x.ttf'."""
    name = _value_name(entry)
    if name is None:
        return None
    rest = entry[len(name) + 1:].strip()
    if not (rest.startswith('"') and rest.endswith('"')):
        return None
    return unescape(rest[1:-1])


def own_wine_font_dirs(prefix) -> set[str]:
    """This prefix's own Wine's font folders, as Wine writes them in the
    registry (lower case, Z: and backslashes): a Wine inside the prefix (the
    old installer's copy), and wherever the prefix's Wine links point (the
    shared store). Wine registers its own Marlett, Symbol and Wingdings from
    there when the host has none, and that is right."""
    root = Path(prefix)
    out = set()
    try:
        children = list(root.iterdir())
    except OSError:
        return out
    for child in children:
        if not (child / "bin" / "wine").exists():
            continue
        for where in {child, child.resolve()}:
            out.add(("z:" + str(where / "share" / "wine" / "fonts")).lower().replace("/", "\\") + "\\")
    return out


def is_other_wines_font(data: str, prefix) -> bool:
    """A registration naming a font in some other Wine's own folder: the bug
    that put Microsoft Yahei, from the system Wine, into Affinity's bold
    interface text. The prefix's own Wine's folder does not count."""
    low = data.lower().replace("/", "\\")
    if "\\share\\wine\\fonts\\" not in low:
        return False
    return not any(low.startswith(d) for d in own_wine_font_dirs(prefix))


def font_file_exists(entry: str, prefix) -> bool:
    """Does the file a font registration names exist, here and now?

    A registration naming nothing is worse than none: Wine keeps the name and
    finds no face. And one naming a font inside another Wine's own folder is
    the bug that put Microsoft Yahei into Affinity's bold interface text -- so
    those are refused even when the file is there."""
    data = _string_data(entry)
    if data is None:
        return True                     # not a plain string: leave it to Wine
    if is_other_wines_font(data, prefix):
        return False
    root = Path(prefix)
    if len(data) > 2 and data[1] == ":":
        letter, rest = data[0].lower(), data[2:].lstrip("\\").replace("\\", "/")
        if letter == "z":
            return Path("/", rest).exists()
        if letter == "c":
            return (root / "drive_c" / rest).exists()
        link = root / "dosdevices" / f"{letter}:"
        return (link / rest).exists()
    return (root / "drive_c" / "windows" / "Fonts" / data).exists()


def add_font_registrations(prefix, regs: dict) -> list[str]:
    """Add the registrations a prefix is missing, for files that exist.
    Returns notes."""
    notes = []
    root = Path(prefix)
    for name in FONT_FILES:
        wanted = {n: e for n, e in (regs.get(name) or {}).items()
                  if font_file_exists(e, root)}
        target = root / name
        if not wanted or not target.is_file():
            continue
        added = add_values(target, FONTS_KEY, wanted)
        if added:
            notes.append(f"{len(added)} font registration(s) added to {name}")
    return notes


def font_full_name(path) -> str | None:
    """The full name (name ID 4) in a TrueType or OpenType file, or None:
    the name Windows registers a font under ("Tahoma Bold"), before
    " (TrueType)". The old installer's reader."""
    import struct
    try:
        data = Path(path).read_bytes()
        count = struct.unpack_from(">H", data, 4)[0]
        table = None
        for i in range(count):
            tag, _, offset, _ = struct.unpack_from(">4sIII", data, 12 + 16 * i)
            if tag == b"name":
                table = offset
                break
        if table is None:
            return None
        _, n, strings = struct.unpack_from(">HHH", data, table)
        found: dict[int, str] = {}
        for i in range(n):
            platform_id, _encoding, language, name_id, length, offset = \
                struct.unpack_from(">HHHHHH", data, table + 6 + 12 * i)
            if name_id != 4:
                continue
            raw = data[table + strings + offset: table + strings + offset + length]
            if platform_id == 3 and language == 0x409:
                found.setdefault(0, raw.decode("utf-16-be", "replace"))
            elif platform_id == 3:
                found.setdefault(1, raw.decode("utf-16-be", "replace"))
            elif platform_id == 1:
                found.setdefault(2, raw.decode("mac_roman", "replace"))
        name = found.get(0) or found.get(1) or found.get(2)
        return name.strip() if name else None
    except (OSError, struct.error, UnicodeError):
        return None


def _font_file_of(entry: str) -> str:
    data = _string_data(entry) or ""
    return data.replace("/", "\\").rsplit("\\", 1)[-1].lower()


def _registered_file(entry: str, fonts: Path) -> Path | None:
    """The file a Fonts value names: a bare name is in windows\\Fonts, a Z:
    path is the host's own file (Wine registers the host's fonts so)."""
    data = (_string_data(entry) or "").replace("/", "\\")
    if not data:
        return None
    if "\\" not in data:
        return fonts / data
    if data[:2].upper() == "Z:":
        return Path(data[2:].replace("\\", "/"))
    return None


def unregistered_font_files(prefix, known: dict[str, str] | None = None) -> list[Path]:
    """Font files in windows\\Fonts that are not registered in both 64-bit
    Fonts keys of system.reg.

    A file whose name is taken in a key by another file that exists counts
    as registered there. Wine registers the host's own fonts (~/.fonts,
    /usr/share/fonts) in these keys, under the same names as the core
    fonts; a host Comic Sans MS saved as ComicSansMS.ttf then holds
    "Comic Sans MS (TrueType)", the prefix's comic.ttf can never be
    registered beside it, and Wine puts the host's entry back at each start
    anyway. known ({file: name}) gives a file's registration name, else
    the font's own full name is read."""
    root = Path(prefix)
    fonts = root / "drive_c" / "windows" / "Fonts"
    try:
        files = sorted(p for p in fonts.iterdir()
                       if p.suffix.lower() in FONT_FILE_SUFFIXES and p.is_file())
    except OSError:
        return []
    known = {k.lower(): v for k, v in (known or {}).items()}
    keys = [read_values(root / "system.reg", key) for key in FONT_KEYS_64]
    have = [{_font_file_of(e) for e in values.values()} for values in keys]
    taken = [{n.strip('"').lower() for n, e in values.items()
              if (f := _registered_file(e, fonts)) is not None and f.is_file()}
             for values in keys]

    def covered(f: Path, i: int) -> bool:
        if f.name.lower() in have[i]:
            return True
        name = known.get(f.name.lower()) or font_full_name(f)
        return bool(name) and f"{name} (TrueType)".lower() in taken[i]

    return [f for f in files if not all(covered(f, i) for i in range(len(keys)))]


def register_every_font(prefix, known: dict[str, str] | None = None) -> list[str]:
    """Register each font file in windows\\Fonts in both 64-bit Fonts keys,
    as the old installer's repair did. A file already registered under some
    name keeps that name; known ({file: name}) names the rest, else the
    font's own full name. Returns notes."""
    root = Path(prefix)
    system = root / "system.reg"
    if not system.is_file():
        return []
    names: dict[str, str] = {}
    for key in FONT_KEYS_64:
        for name, entry in read_values(system, key).items():
            names.setdefault(_font_file_of(entry), name.strip('"'))
    known = {k.lower(): v for k, v in (known or {}).items()}
    wanted: dict[str, str] = {}
    for f in unregistered_font_files(root, known):
        name = names.get(f.name.lower())
        if name is None:
            full = known.get(f.name.lower()) or font_full_name(f)
            if not full:
                continue
            name = f"{full} (TrueType)"
        esc = name.replace("\\", "\\\\").replace('"', '\\"')
        wanted[f'"{esc}"'] = f'"{esc}"="{f.name}"\n'
    notes = []
    for key in FONT_KEYS_64:
        added = add_values(system, key, wanted)
        if added:
            notes.append(f"{len(added)} font registration(s) added to "
                         f"{key.replace(chr(92) * 2, chr(92))}")
    return notes


def remove_other_wines_fonts(prefix) -> list[str]:
    """Remove registrations naming another Wine's font folder, from both
    64-bit Fonts keys and the user's External Fonts. Returns the font names
    removed."""
    root = Path(prefix)
    gone: list[str] = []
    for hive, key in [("system.reg", k) for k in FONT_KEYS_64] + [("user.reg", EXTERNAL_FONTS_KEY)]:
        regs = read_values(root / hive, key)
        foreign = [n for n, e in regs.items() if is_other_wines_font(_string_data(e) or "", root)]
        if foreign:
            gone += [n.strip('"').removesuffix(" (TrueType)")
                     for n in remove_values(root / hive, key, foreign)]
    return sorted(set(gone))


def other_wines_fonts(prefix) -> list[str]:
    """The font names remove_other_wines_fonts would remove."""
    root = Path(prefix)
    out = set()
    for hive, key in [("system.reg", k) for k in FONT_KEYS_64] + [("user.reg", EXTERNAL_FONTS_KEY)]:
        for n, e in read_values(root / hive, key).items():
            if is_other_wines_font(_string_data(e) or "", root):
                out.add(n.strip('"').removesuffix(" (TrueType)"))
    return sorted(out)

