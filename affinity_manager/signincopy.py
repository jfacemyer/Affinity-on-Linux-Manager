"""The Canva sign-in, carried from one prefix to another.

Affinity keeps its Canva sign-in in the Windows credential store, not with
its settings: CredWrite entries named "com.canva.affinity.CanvaAccessToken/..."
and "com.canva.affinity.SessionToken/...". Wine keeps those in user.reg under
HKCU\\Software\\Wine\\Credential Manager, each password encrypted (RC4, Wine's
SystemFunction032) with an 8-byte EncryptionKey stored in the same key, which
every prefix makes for itself. So the entries cannot simply be copied: each is
decrypted with the source prefix's key and encrypted again with the
destination's.

Only the Canva entries move; any other credential in the destination is left
as it is, and so is its EncryptionKey (a prefix without one gets one, as Wine
would make it). Edits user.reg, so the destination's Wine must not be running:
the wineserver writes the registry back from memory when it exits.

The credentials alone are not enough (measured 2026-12-07). A new prefix
holding byte-identical, still-valid tokens opened on the sign-in page, and
its Affinity never logged a "User context". Three things have to travel:

- the credentials (above);
- Affinity's session record, Common/<version>/cs.dat with cs.json, which
  names the signed-in account;
- Affinity's own "Machine ID" (HKLM/Software/Serif/Affinity), made at first
  start. cs.dat is tied to it: with the record but the destination's own ID,
  libacs logs "Hardware ID mismatch after deserialising session data!",
  throws the session away and asks again. Windows' MachineGuid is not part
  of it (tried alone, and with the record: still asked).

With all three, the destination started signed in. Whatever the destination
had is set aside, never deleted: its record renamed .before-copy-<stamp>,
and its Machine ID written beside them as machine-id.before-copy-<stamp>, so
that putting the old record back can bring its ID back with it.

Snapshots, and so settings and program backups, keep the sign-in too:
export() writes the three things into a folder laid out like a prefix (a
user.reg holding only the Canva entries and their EncryptionKey, a system.reg
holding only the Machine ID, and the account record under drive_c), and
copy() reads that folder as it reads a prefix. The entries stay encrypted as
they were, with their key beside them: no more and no less protected than in
the prefix they came from.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

from . import prefsseed, regfile

CRED_KEY = r"Software\\Wine\\Credential Manager"
CANVA = "Generic: com.canva.affinity."
KEY_SIZE = 8
# Affinity's record of the signed-in account, in Roaming/Affinity/Common/<version>.
ACCOUNT_FILES = ("cs.dat", "cs.json")
# Affinity's own machine identity, which cs.dat is tied to. In system.reg.
MACHINE_KEY = r"Software\\Serif\\Affinity"
MACHINE_VALUE = '"Machine ID"'


def rc4(key: bytes, data: bytes) -> bytes:
    """RC4, which is what Wine's SystemFunction032 is; its own inverse."""
    s = list(range(256))
    j = 0
    for i in range(256):
        j = (j + s[i] + key[i % len(key)]) & 0xFF
        s[i], s[j] = s[j], s[i]
    out = bytearray()
    i = j = 0
    for byte in data:
        i = (i + 1) & 0xFF
        j = (j + s[i]) & 0xFF
        s[i], s[j] = s[j], s[i]
        out.append(byte ^ s[(s[i] + s[j]) & 0xFF])
    return bytes(out)


def _hex_data(entry: str) -> bytes | None:
    """The bytes of a '"Name"=hex:aa,bb,\\ ...' entry, or None for any other type."""
    _, _, value = entry.partition("=")
    if not value.startswith("hex:"):
        return None
    text = value[4:].replace("\\\n", "").replace("\\\r\n", "")
    parts = [p.strip() for p in text.replace("\n", "").split(",") if p.strip()]
    return bytes(int(p, 16) for p in parts)


def _hex_entry(name: str, data: bytes) -> str:
    return f"{name}=hex:" + ",".join(f"{b:02x}" for b in data) + "\n"


def _user_reg(prefix) -> Path:
    return Path(prefix).expanduser() / "user.reg"


def _subkeys(path: Path) -> list[str]:
    """The Canva entries' keys, as written in the file."""
    try:
        lines = regfile._lines(path)
    except OSError:
        return []
    start = CRED_KEY + "\\\\" + CANVA
    return [regfile._header_key(line) for line in lines
            if regfile._is_header(line) and regfile._header_key(line).startswith(start)]


def _encryption_key(path: Path) -> bytes | None:
    entry = regfile.read_values(path, CRED_KEY).get('"EncryptionKey"')
    data = _hex_data(entry) if entry else None
    return data if data is not None and len(data) == KEY_SIZE else None


def signed_in(prefix) -> int:
    """How many Canva sign-in entries a prefix holds (0: not signed in)."""
    path = _user_reg(prefix)
    return len(_subkeys(path)) if _encryption_key(path) is not None else 0


def _drop_sections(path: Path, keys: list[str]) -> None:
    """Remove whole keys (header and values) from a registry file, atomically."""
    if not keys:
        return
    wanted = {k.lower() for k in keys}
    lines = regfile._lines(path)
    out: list[str] = []
    skipping = False
    for line in lines:
        if regfile._is_header(line):
            skipping = regfile._header_key(line).lower() in wanted
            if skipping and out and not out[-1].strip():
                out.pop()                   # the blank line before it, too
        if not skipping:
            out.append(line)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text("".join(out), encoding=regfile.ENCODING)
    try:
        os.chmod(tmp, path.stat().st_mode & 0o7777)
    except OSError:
        pass
    tmp.replace(path)


def account_dir(prefix) -> Path | None:
    """The Common/<version> folder holding a prefix's account record (the
    newest, if several Windows users or versions have one)."""
    users = Path(prefix).expanduser() / "drive_c" / "users"
    found = sorted(users.glob("*/AppData/Roaming/Affinity/Common/*/cs.dat"),
                   key=lambda f: f.stat().st_mtime) if users.is_dir() else []
    return found[-1].parent if found else None


def machine_id(prefix) -> str | None:
    """Affinity's Machine ID line in a prefix's system.reg, or None."""
    reg = Path(prefix).expanduser() / "system.reg"
    if not reg.is_file():
        return None
    entry = regfile.read_values(reg, MACHINE_KEY).get(MACHINE_VALUE)
    return entry.rstrip("\r\n") if entry else None


def copy_machine_id(source_prefix, dest_prefix, aside_dir: Path | None = None) -> bool:
    """Give the destination the source's Machine ID; True if it changed. A
    different ID the destination had is written to aside_dir (its account
    folder) first. A source Affinity never started has none: nothing moves."""
    theirs = machine_id(source_prefix)
    reg = Path(dest_prefix).expanduser() / "system.reg"
    if theirs is None or not reg.is_file():
        return False
    mine = machine_id(dest_prefix)
    if mine == theirs:
        return False
    if mine and aside_dir is not None:
        aside_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%d-%H%M%S")
        (aside_dir / f"machine-id.before-copy-{stamp}").write_text(
            f"[HKLM\\{MACHINE_KEY}]\n{mine}\n")
    regfile.set_values(reg, MACHINE_KEY, {MACHINE_VALUE: theirs + "\n"})
    return True


def copy_account(source_prefix, dest_prefix) -> list[str]:
    """Carry Affinity's account record (ACCOUNT_FILES) into the destination's
    Common/<version>; the names of the files carried. A destination file that
    differs is renamed aside first; an identical one is left alone."""
    src = account_dir(source_prefix)
    if src is None:
        return []
    settings = prefsseed.destination_for(dest_prefix, src.name)
    dst = settings.parent.parent.parent / "Common" / settings.parent.name
    stamp = time.strftime("%Y-%m-%d-%H%M%S")
    carried = []
    for name in ACCOUNT_FILES:
        f = src / name
        if not f.is_file():
            continue
        data = f.read_bytes()
        target = dst / name
        if target.is_file() and target.read_bytes() == data:
            carried.append(name)
            continue
        if target.exists():
            target.rename(target.with_name(f"{name}.before-copy-{stamp}"))
        dst.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(name + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(target)
        carried.append(name)
    if carried:
        copy_machine_id(source_prefix, dest_prefix, dst)
    return carried


def _preamble(path: Path) -> str:
    """A registry file's lines before its first key: Wine's header."""
    out = []
    for line in regfile._lines(path):
        if regfile._is_header(line):
            break
        out.append(line)
    return "".join(out) or "WINE REGISTRY Version 2\n\n"


def _private(path: Path, text: str | bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if isinstance(text, bytes):
        path.write_bytes(text)
    else:
        path.write_text(text, encoding=regfile.ENCODING)
    os.chmod(path, 0o600)


def export(prefix, folder) -> int:
    """Write a prefix's Canva sign-in into folder, laid out like a prefix, so
    that copy(folder, another prefix) puts it back. Returns how many entries
    were written; 0, and nothing written, when the prefix is not signed in.
    The prefix is only read: its Wine may be running."""
    src = _user_reg(prefix)
    key = _encryption_key(src)
    keys = _subkeys(src)
    if key is None or not keys:
        return 0
    folder = Path(folder)
    user = folder / "user.reg"
    _private(user, _preamble(src))
    regfile.add_values(user, CRED_KEY, {'"EncryptionKey"': _hex_entry('"EncryptionKey"', key)})
    for k in keys:
        regfile.add_values(user, k, regfile.read_values(src, k))
    theirs = machine_id(prefix)
    system = Path(prefix).expanduser() / "system.reg"
    if theirs is not None:
        _private(folder / "system.reg", _preamble(system))
        regfile.add_values(folder / "system.reg", MACHINE_KEY, {MACHINE_VALUE: theirs + "\n"})
    record = account_dir(prefix)
    if record is not None:
        users = Path(prefix).expanduser() / "drive_c" / "users"
        target = folder / "drive_c" / "users" / record.relative_to(users)
        for name in ACCOUNT_FILES:
            f = record / name
            if f.is_file():
                _private(target / name, f.read_bytes())
                os.utime(target / name, (f.stat().st_atime, f.stat().st_mtime))
    return len(keys)


def copy(source_prefix, dest_prefix) -> int:
    """Carry the Canva sign-in from source_prefix (a prefix, or a folder
    export() wrote) into dest_prefix, replacing any Canva sign-in the
    destination had. Returns how many entries were
    carried (0 when the source is not signed in). The destination's Wine must
    not be running; the source's may (it is only read)."""
    src, dst = _user_reg(source_prefix), _user_reg(dest_prefix)
    src_key = _encryption_key(src)
    keys = _subkeys(src)
    if src_key is None or not keys:
        return 0
    if not dst.is_file():
        raise FileNotFoundError(f"{dst} is not there: Wine has not set this prefix up yet")
    entries: list[tuple[str, dict[str, str]]] = []
    for key in keys:
        values = regfile.read_values(src, key)
        carried = {}
        for name, entry in values.items():
            if name == '"Password"':
                blob = _hex_data(entry)
                if blob is None:
                    break                   # not what Wine writes: leave this one out
                entry = _hex_entry(name, rc4(src_key, blob))   # decrypted here...
            carried[name] = entry
        else:
            entries.append((key, carried))
    dst_key = _encryption_key(dst)
    if dst_key is None:
        dst_key = os.urandom(KEY_SIZE)
        regfile.set_values(dst, CRED_KEY, {'"EncryptionKey"': _hex_entry('"EncryptionKey"', dst_key)})
    _drop_sections(dst, _subkeys(dst))
    for key, carried in entries:
        if '"Password"' in carried:
            plain = _hex_data(carried['"Password"'])
            assert plain is not None
            carried['"Password"'] = _hex_entry('"Password"', rc4(dst_key, plain))  # ...and encrypted again
        regfile.add_values(dst, key, carried)
    if entries:
        copy_account(source_prefix, dest_prefix)
    return len(entries)
