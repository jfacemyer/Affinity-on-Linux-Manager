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
"""

from __future__ import annotations

import os
from pathlib import Path

from . import regfile

CRED_KEY = r"Software\\Wine\\Credential Manager"
CANVA = "Generic: com.canva.affinity."
KEY_SIZE = 8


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


def copy(source_prefix, dest_prefix) -> int:
    """Carry the Canva sign-in from source_prefix into dest_prefix, replacing
    any Canva sign-in the destination had. Returns how many entries were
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
    return len(entries)
