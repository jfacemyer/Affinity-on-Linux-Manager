#!/usr/bin/env python3
"""Colored tool icons for Affinity 3 in a Wine prefix.

Affinity 3 draws its tool icons in gray. Return Affinity Colors (rafcol, by
Shawn Beachy, public domain) puts version 2's colored icons back by rewriting
the icon resources in Serif.Affinity.dll. This runs the pinned rafcol release
inside the prefix, with the prefix's own Wine, and keeps the original DLL so
it can be put back.

    python3 return-colors.py PREFIX             color the icons
    python3 return-colors.py --restore PREFIX   put the gray icons back
    python3 return-colors.py --status PREFIX    say which icons it has

PREFIX is the prefix's folder, for example ~/.AffinityLinuxManager/MyPrefix.
Close Affinity in that prefix first. Run it again after each Affinity update:
an update brings the gray icons back.

The original DLL is kept in a folder beside the prefix,
PREFIX-return-colors-backup, one subfolder per Affinity build. Rename it with
the prefix if you rename the prefix, and delete it when you delete the prefix.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

RAFCOL_VERSION = "3.0.1"
RAFCOL_URL = ("https://github.com/ShawnTheBeachy/return-affinity-colors/releases/download/"
              "v3.0.1/rafcol.exe")
RAFCOL_SHA256 = "225d423adc2c6410886088701668e39236d58f830ae6799aff6b1fd79fd7d38a"
RAFCOL_SIZE = 93556887

APP = Path("drive_c") / "Program Files" / "Affinity" / "Affinity"
WIN_APP = r"C:\Program Files\Affinity\Affinity"
# rafcol writes its own backup and a temporary file beside its exe, so it runs
# from here, a path Wine needs no translation for (these prefixes have no Z:).
TMP = Path("drive_c") / "windows" / "temp" / "return-colors"
WIN_TMP = r"C:\windows\temp\return-colors"
WINE_LINKS = ("Affinity-on-Linux-Wine", "ElementalWarriorWine")
DLL = "Serif.Affinity.dll"
KEPT = "Serif.Affinity.dll.original"
NOTE = "return-colors.json"


class Refused(Exception):
    """Something is not right; nothing was changed."""


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def product_version(exe: Path) -> str | None:
    """The ProductVersion in a PE's version resource, or None."""
    try:
        blob = exe.read_bytes()
    except OSError:
        return None
    key = "ProductVersion".encode("utf-16-le")
    at = blob.find(key)
    if at < 0:
        return None
    text = blob[at + len(key): at + len(key) + 128].decode("utf-16-le", "ignore")
    match = re.search(r"\d+\.\d+\.\d+(\.\d+)?", text)
    return match.group(0) if match else None


def backup_root(prefix: Path) -> Path:
    return prefix.parent / f"{prefix.name}-return-colors-backup"


def notes(prefix: Path) -> list[tuple[Path, dict]]:
    """(folder, note) for every build this helper colored in the prefix."""
    out = []
    root = backup_root(prefix)
    if root.is_dir():
        for folder in sorted(root.iterdir()):
            try:
                note = json.loads((folder / NOTE).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(note, dict) and (folder / KEPT).is_file():
                out.append((folder, note))
    return out


def find_wine(prefix: Path) -> Path:
    """The prefix's own Wine. Never another one: a different Wine updates
    the prefix to itself the moment it runs there."""
    for name in WINE_LINKS:
        wine = prefix / name / "bin" / "wine"
        if wine.is_file():
            return wine
    raise Refused(f"No Wine of its own found in {prefix} (looked for {', '.join(WINE_LINKS)}). "
                  "Running another Wine there would update the prefix to that Wine, so nothing "
                  "was done.")


def busy(prefix: Path) -> list[str]:
    """Processes running in this prefix, as 'pid name'."""
    want = str(prefix.resolve())
    found = []
    for env_file in Path("/proc").glob("[0-9]*/environ"):
        try:
            env = env_file.read_bytes().split(b"\0")
        except OSError:
            continue
        for item in env:
            if item.startswith(b"WINEPREFIX="):
                value = item[len(b"WINEPREFIX="):].decode(errors="replace")
                try:
                    same = str(Path(value).expanduser().resolve()) == want
                except OSError:
                    same = False
                if same:
                    pid = env_file.parent.name
                    try:
                        name = (env_file.parent / "comm").read_text().strip()
                    except OSError:
                        name = "?"
                    found.append(f"{pid} {name}")
                break
    return found


def check_prefix(prefix: Path) -> Path:
    dll = prefix / APP / DLL
    if not dll.is_file():
        raise Refused(f"There is no Affinity in {prefix} ({dll} is missing).")
    return dll


def state(prefix: Path) -> tuple[str, tuple[Path, dict] | None]:
    """'colored', 'original' or 'other', and the note it matched."""
    current = sha256_of(check_prefix(prefix))
    for folder, note in notes(prefix):
        if note.get("colored") == current:
            return "colored", (folder, note)
        if note.get("original") == current:
            return "original", (folder, note)
    return "other", None


def cache_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "AffinityOnLinux" / "rafcol"


def fetch_rafcol() -> Path:
    """rafcol.exe, downloaded once and checked against its pinned SHA-256."""
    dest = cache_dir() / f"rafcol-{RAFCOL_VERSION}.exe"
    if dest.is_file() and sha256_of(dest) == RAFCOL_SHA256:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_name(dest.name + ".partial")
    print(f"Downloading Return Affinity Colors {RAFCOL_VERSION} ({RAFCOL_SIZE // 1_000_000} MB)...")
    request = urllib.request.Request(RAFCOL_URL, headers={"User-Agent": "return-colors.py"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response, open(partial, "wb") as out:
            done, shown = 0, -1
            while True:
                block = response.read(1 << 20)
                if not block:
                    break
                out.write(block)
                done += len(block)
                tenth = done * 10 // RAFCOL_SIZE
                if tenth != shown:
                    shown = tenth
                    print(f"  {min(tenth * 10, 100)}%", flush=True)
    except OSError as exc:
        partial.unlink(missing_ok=True)
        raise Refused(f"The download failed: {exc}") from exc
    if sha256_of(partial) != RAFCOL_SHA256:
        partial.unlink(missing_ok=True)
        raise Refused("The download is not the pinned rafcol.exe (its SHA-256 differs); "
                      "it was deleted and nothing was changed.")
    partial.replace(dest)
    return dest


def run_rafcol(prefix: Path, wine: Path, rafcol: Path) -> str:
    tmp = prefix / TMP
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    exe = tmp / "rafcol.exe"
    try:
        os.link(rafcol, exe)
    except OSError:
        shutil.copyfile(rafcol, exe)
    env = dict(os.environ, WINEPREFIX=str(prefix), WINEDEBUG="-all",
               WINEDLLOVERRIDES="winemenubuilder.exe=d")
    env.pop("WINEARCH", None)
    try:
        done = subprocess.run([str(wine), WIN_TMP + r"\rafcol.exe", "colorize", WIN_APP,
                               "--backup", WIN_TMP],
                              env=env, cwd=str(tmp), capture_output=True, text=True,
                              errors="replace", timeout=900, check=False)
        output = done.stdout + done.stderr
    except subprocess.TimeoutExpired as exc:
        output = f"rafcol did not finish within 15 minutes: {exc}"
    finally:
        server = wine.with_name("wineserver")
        if server.is_file():
            subprocess.run([str(server), "-w"], env=env, timeout=120, check=False)
        shutil.rmtree(tmp, ignore_errors=True)
    return output


def colorize(prefix: Path) -> None:
    dll = check_prefix(prefix)
    what, _matched = state(prefix)
    if what == "colored":
        print("The icons in this prefix are colored already. Nothing to do.")
        return
    wine = find_wine(prefix)
    running = busy(prefix)
    if running:
        raise Refused("Something is running in this prefix; close Affinity there first.\n  "
                      + "\n  ".join(running))
    original = sha256_of(dll)
    version = product_version(prefix / APP / "Affinity.exe") or "unknown"
    folder = backup_root(prefix) / original[:16]
    folder.mkdir(parents=True, exist_ok=True)
    kept = folder / KEPT
    if not kept.is_file() or sha256_of(kept) != original:
        partial = folder / (KEPT + ".partial")
        shutil.copyfile(dll, partial)
        if sha256_of(partial) != original:
            partial.unlink(missing_ok=True)
            raise Refused("The copy of Serif.Affinity.dll does not match the original; "
                          "nothing was changed.")
        partial.replace(kept)
    print(f"Kept the original Serif.Affinity.dll (Affinity {version}) in {folder}")
    rafcol = fetch_rafcol()
    print("Running Return Affinity Colors in the prefix...")
    output = run_rafcol(prefix, wine, rafcol)
    colored = sha256_of(dll)
    if colored == original:
        print(output)
        raise Refused("Return Affinity Colors changed nothing (its output is above). "
                      "The original is kept; the icons are as they were.")
    (folder / NOTE).write_text(json.dumps({
        "affinity": version, "original": original, "colored": colored,
        "rafcol": RAFCOL_VERSION, "date": time.strftime("%Y-%m-%dT%H:%M:%S")}, indent=1) + "\n",
        encoding="utf-8")
    (folder / "rafcol.log").write_text(output, encoding="utf-8")
    lines = output.splitlines()
    merged = sum("Merged v2 resource" in line for line in lines)
    unmatched = sum("Failed to resolve v2 resource" in line for line in lines)
    failed = [line for line in lines if "Failed to merge" in line]
    gray = ("" if not unmatched else
            " 1 has no version 2 image (a tool new in Affinity 3) and stays gray." if unmatched == 1
            else f" {unmatched} have no version 2 image (tools new in Affinity 3) and stay gray.")
    print(f"Colored {merged} icon images.{gray}")
    for line in failed:
        print(f"  {line}")
    print("Done. Start Affinity to see the colored icons. Run this again after each "
          "Affinity update; --restore puts the gray icons back.")


def restore(prefix: Path) -> None:
    dll = check_prefix(prefix)
    what, matched = state(prefix)
    if what == "original":
        print("This prefix has Affinity's own gray icons. Nothing to do.")
        return
    if what != "colored" or matched is None:
        raise Refused("Serif.Affinity.dll is neither the colored copy this helper made nor an "
                      "original it kept. Most likely Affinity was updated, which put its own "
                      "gray icons back already. Nothing was changed.")
    running = busy(prefix)
    if running:
        raise Refused("Something is running in this prefix; close Affinity there first.\n  "
                      + "\n  ".join(running))
    folder, note = matched
    partial = dll.with_name(DLL + ".restoring")
    shutil.copyfile(folder / KEPT, partial)
    if sha256_of(partial) != note.get("original"):
        partial.unlink(missing_ok=True)
        raise Refused(f"The kept original in {folder} is damaged; nothing was changed.")
    os.replace(partial, dll)
    print(f"The gray icons are back (Affinity {note.get('affinity', 'unknown')}). The kept "
          f"original stays in {folder}.")


def status(prefix: Path) -> None:
    what, matched = state(prefix)
    version = product_version(prefix / APP / "Affinity.exe") or "unknown"
    if what == "colored" and matched:
        print(f"Colored icons, made {matched[1].get('date', '?')} with rafcol "
              f"{matched[1].get('rafcol', '?')} (Affinity {version}).")
    elif what == "original":
        print(f"Affinity's own gray icons (Affinity {version}); a kept original is there.")
    else:
        print(f"Affinity's own icons as installed (Affinity {version}), as far as this helper "
              "knows: it has not colored this build.")
    for folder, note in notes(prefix):
        print(f"  kept: {folder.name} (Affinity {note.get('affinity', '?')})")


def candidates() -> list[Path]:
    base = Path(os.environ.get("AFFINITY_MANAGER_HOME") or Path.home() / ".AffinityLinuxManager")
    if not base.is_dir():
        return []
    return [d for d in sorted(base.iterdir()) if (d / APP / DLL).is_file()]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="return-colors.py",
        description="Colored tool icons for Affinity 3 in a Wine prefix (Return Affinity Colors).")
    parser.add_argument("prefix", nargs="?", help="the prefix's folder")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--restore", action="store_true", help="put Affinity's gray icons back")
    group.add_argument("--status", action="store_true", help="say which icons the prefix has")
    args = parser.parse_args(argv)
    if not args.prefix:
        parser.print_usage()
        found = candidates()
        if found:
            print("\nPrefixes with Affinity:")
            for d in found:
                print(f"  {d}")
        return 2
    prefix = Path(args.prefix).expanduser().resolve()
    try:
        if args.restore:
            restore(prefix)
        elif args.status:
            status(prefix)
        else:
            colorize(prefix)
    except Refused as exc:
        print(f"Not done: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
