"""Which WebView2 runtime draws Affinity's Help, read from and written to a
prefix's registry files (decision 7, queue A4).

Microsoft's Fixed Version runtime is unpacked once into the shared store
(Store/webview2-fixed/<version>) and used in place by every prefix. A prefix
selects it with WebView2's own policy value,

    HKCU\\Software\\Policies\\Microsoft\\Edge\\WebView2\\BrowserExecutableFolder
        "Affinity.exe" = "Z:\\...\\Store\\webview2-fixed\\<version>"

which the WebView2 loader inside Affinity reads whenever it creates a
browser, however Affinity was started: from the menu, a document's
double-click or the Canva sign-in link. An environment variable
(WEBVIEW2_BROWSER_EXECUTABLE_FOLDER) does the same, but only for launches
that pass through a launcher that sets it. Microsoft documents both:
CreateCoreWebView2EnvironmentWithOptions, "may be overridden by values
either specified in environment variables or in the registry". The value
name is the program's file name; an Application User Model ID would be
looked up first, and Affinity's has no value, so the file name is used.

Like the Evergreen runtime, msedgewebview2.exe must still run as Windows 7:
as Windows 11 its browser process crashes, Help stays empty, and Affinity
itself dies on the next opening (measured with 159.0.4402.55, 2026-12-16).

Only reads and edits files: the prefix must be quiet when this writes.
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from pathlib import Path

from .. import regfile

POLICY = r"Software\\Policies\\Microsoft\\Edge\\WebView2\\BrowserExecutableFolder"
APP = '"Affinity.exe"'
APPDEFAULTS = r"Software\\Wine\\AppDefaults\\msedgewebview2.exe"
STORE_KIND = "webview2-fixed"
EXE = "msedgewebview2.exe"


def _drives(prefix: Path) -> list[tuple[str, Path]]:
    """[(letter, where it leads)], for the prefix's drive letters that lead
    to a folder: c: -> drive_c, z: -> /, and any others it has."""
    out = []
    devices = Path(prefix) / "dosdevices"
    try:
        entries = sorted(devices.iterdir())
    except OSError:
        return out
    for entry in entries:
        name = entry.name.lower()
        if len(name) != 2 or name[1] != ":" or not name[0].isalpha():
            continue                    # com1, d:: (raw devices) and the like
        try:
            target = entry.resolve(strict=True)
        except OSError:
            continue
        if target.is_dir():
            out.append((name[0], target))
    return out


def windows_path(prefix: Path, path: Path) -> str | None:
    """path as Wine in this prefix names it, through the drive letter that
    leads closest to it (normally z:, which leads to /), or None when no
    drive reaches it."""
    try:
        real = Path(path).resolve(strict=True)
    except OSError:
        return None
    best: tuple[int, str, Path] | None = None
    for letter, target in _drives(prefix):
        if real.is_relative_to(target):
            depth = len(target.parts)
            if best is None or depth > best[0]:
                best = (depth, letter, target)
    if best is None:
        return None
    _depth, letter, target = best
    rest = real.relative_to(target).parts
    return f"{letter.upper()}:\\" + "\\".join(rest)


def unix_path(prefix: Path, data: str) -> Path | None:
    """The folder a Windows path in this prefix leads to, or None when its
    drive letter is not one the prefix has."""
    if len(data) < 2 or data[1] != ":" or not data[0].isalpha():
        return None
    drives = dict(_drives(prefix))
    target = drives.get(data[0].lower())
    if target is None:
        return None
    rest = [p for p in data[2:].replace("/", "\\").split("\\") if p]
    return target.joinpath(*rest)


def policy(prefix: Path) -> str | None:
    """The folder the policy names for Affinity.exe, as written (a Windows
    path), or None when the prefix has no such value."""
    entry = regfile.read_values(Path(prefix) / "user.reg", POLICY).get(APP)
    if entry is None:
        return None
    data = entry.split("=", 1)[1].strip() if "=" in entry else ""
    if len(data) >= 2 and data.startswith('"') and data.endswith('"'):
        return regfile.unescape(data[1:-1])
    return None


def policy_folder(prefix: Path) -> Path | None:
    """The folder the policy leads to on this machine, or None."""
    named = policy(prefix)
    return unix_path(prefix, named) if named else None


def has_runtime(folder: Path | None) -> bool:
    return folder is not None and (folder / EXE).is_file()


def store_version(folder: Path | None, store_root: Path) -> str | None:
    """The version, when folder is a Fixed Version runtime in the given
    store (Store/webview2-fixed/<version>)."""
    if folder is None:
        return None
    try:
        real = folder.resolve()
        kind = (store_root / STORE_KIND).resolve()
    except OSError:
        return None
    return real.name if real.parent == kind else None


def set_policy(prefix: Path, data: str) -> None:
    regfile.set_values(Path(prefix) / "user.reg", POLICY,
                       {APP: f"{APP}=\"{regfile.escape(data)}\""})


def clear_policy(prefix: Path) -> bool:
    """Take Affinity.exe's value out of the policy. True when there was one."""
    return bool(regfile.remove_values(Path(prefix) / "user.reg", POLICY, [APP]))


def users(folder: Path, prefixes: Iterable[Path]) -> list[Path]:
    """The prefixes whose policy leads to this folder: a Fixed Version
    runtime they use in place, so it must stay."""
    try:
        want = Path(folder).resolve()
    except OSError:
        return []
    out = []
    for p in prefixes:
        found = policy_folder(Path(p))
        if found is None:
            continue
        try:
            if os.path.samefile(found, want) or found.resolve() == want:
                out.append(Path(p))
        except OSError:
            continue
    return out
