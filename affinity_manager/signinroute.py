"""Where an affinity:// link goes: the end of the Canva sign-in.

Signing in opens the browser, and when it is done there the browser hands an
affinity:// link to whatever is registered for it. That used to be the
Default prefix's own launcher, so signing in in any other prefix could not
finish: the link went to the Default, which either was not running or was
the wrong Affinity (iosephus, 2026-12-10). Trying a new prefix meant making it
the Default first.

This is the registered handler instead. It sends the link to the Affinity
that asked for it, which is the only one that can use it: Affinity keeps the
sign-in's exchange id in memory from the click on Log in, and
CanvaSignInController.ConsumeCallbackUrl drops, without a word, a link whose
exchange id is not that one (read from Serif.Affinity.dll, measured on 3.3.3,
2026-12-11). So:

- Affinity running in one managed prefix: there.
- Running in several: the one the loader's fixes recorded as waiting for
  this exchange id (sign-in-pending, beside the loader's log); with a loader
  that does not record it, the one started most recently, which is a guess.
- Running nowhere: nothing is started. A new Affinity would drop the link,
  so the user is told to start Affinity and sign in again.

Only prefixes whose Wine can take the callback get it (defaultentry.
sign_in_supported): elsewhere it crashes the running Affinity. Nor do prefixes
without .NET's WinRT facades (the manager's "winrt-facades" row): .NET cannot
compile the code that reads the link, and the exception leaves the sign-in
window open and the main window black.

Affinity running in a prefix the manager does not list is not guessed at,
but it can prove it asked: when its loader recorded this exchange id, the
link goes there, handed over by the prefix's own affinity-on-linux.exe under
the Wine that is running it (read from /proc), with the same two checks.
Otherwise nothing is passed on, and the notification says how to make that
install one the sign-in can reach. pi317's AppImage, started from a terminal
while a managed prefix was the Default, signed in and never heard back
(2026-12-21).

The manager copies this file, with liveness.py beside it, into its own
directory (defaultentry.install_router) and writes routes.json there: each
managed prefix's launch command. Installs the manager does not list can add
their own beside it, one file each in routes.d (an AppImage that leaves
another install the Default: appimagedefault.register_route); routes.json
wins for a prefix both name. Run as `python3 -I affinity_sign_in.py <link>`;
standard library only, so it runs without the manager or Qt.

The link is a short-lived credential: never logged, only its length.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

try:
    from . import liveness
except ImportError:                 # run as the installed copy, liveness beside it
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import liveness  # type: ignore[no-redef]  # ty: ignore[import-not-found]

SCHEME = "affinity://"
ROUTES = "routes.json"
ROUTES_DIR = "routes.d"
# The launcher the loader installs beside Affinity.exe: it hands a link or a
# document to the running Affinity instead of starting a second one.
LAUNCHER = "drive_c/Program Files/Affinity/*/affinity-on-linux.exe"
LOG ="sign-in.log"
LOG_KEEP = 200                      # lines
# System.Runtime.WindowsRuntime in the GAC: checks.WINRT_FACADES, the first one.
FACADE = ("drive_c/windows/Microsoft.NET/assembly/GAC_MSIL/System.Runtime.WindowsRuntime/"
          "v4.0_4.0.0.0__b77a5c561934e089/System.Runtime.WindowsRuntime.dll")
# Written by the loader's fixes (SignInMarkerPatch) when Affinity opens the
# browser to sign in: the exchange id it now waits for.
PENDING = "drive_c/users/*/AppData/Local/AffinityOnLinux/sign-in-pending"


def _is_route(r) -> bool:
    return isinstance(r, dict) and bool(r.get("path")) and bool(r.get("argv"))


def load_routes(folder: Path) -> dict:
    """routes.json, with the routes.d files' prefixes added after its own."""
    try:
        data = json.loads((folder / ROUTES).read_text())
    except (OSError, ValueError):
        data = None
    prefixes = data.get("prefixes") if isinstance(data, dict) else None
    if not isinstance(data, dict) or not isinstance(prefixes, list):
        prefixes = []
        data = {"default": None, "prefixes": prefixes}
    known = {liveness._realpath(r["path"]) for r in prefixes if _is_route(r)}
    try:
        extra = sorted((folder / ROUTES_DIR).glob("*.json"))
    except OSError:
        extra = []
    for f in extra:
        try:
            r = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if _is_route(r) and liveness._realpath(r["path"]) not in known:
            known.add(liveness._realpath(r["path"]))
            prefixes.append(r)
    return data


def _affinity_processes(proc_root="/proc"):
    """(real prefix, WINEPREFIX as set, start time, executable, environment)
    for each Affinity.exe running. Matched on the process's own WINEPREFIX, as
    liveness does."""
    proc = Path(proc_root)
    boot = liveness._boot_time(proc)
    try:
        ticks = os.sysconf("SC_CLK_TCK")
    except (ValueError, OSError):
        ticks = 100
    try:
        entries = [e for e in proc.iterdir() if e.name.isdigit()]
    except OSError:
        return
    for entry in entries:
        try:
            if (entry / "comm").read_text().strip() != "Affinity.exe":
                continue
            environ = (entry / "environ").read_bytes()
        except OSError:
            continue
        env = {}
        for item in environ.split(b"\0"):
            name, sep, value = item.partition(b"=")
            if sep:
                env[name.decode("utf-8", "replace")] = value.decode("utf-8", "replace")
        prefix = env.get("WINEPREFIX")
        if not prefix:
            continue
        try:
            exe = os.readlink(entry / "exe")
        except OSError:
            exe = ""
        yield (liveness._realpath(prefix), prefix, liveness._start_time(entry, boot, ticks),
               exe, env)


def running_affinity(proc_root="/proc") -> dict[str, float]:
    """Each prefix with Affinity.exe running in it (real path), and when the
    newest of them started."""
    found: dict[str, float] = {}
    for where, _, started, _, _ in _affinity_processes(proc_root):
        found[where] = max(started, found.get(where, 0.0))
    return found


def _wine_root(exe: str) -> Path | None:
    """The Wine build running a process: the folder above lib/wine whose
    bin/wine is there (the process itself is lib/wine/<arch>-unix/wine or
    wine-preloader)."""
    for parent in Path(exe).parents if exe else ():
        if (parent / "bin" / "wine").is_file():
            return parent
    return None


def _wine_takes_sign_in(root: Path) -> bool:
    """A Wine that resolves WinRT namespaces (defaultentry.sign_in_supported's
    test): its wintypes.dll names the WinMetadata folder."""
    wintypes = root / "lib" / "wine" / "x86_64-windows" / "wintypes.dll"
    try:
        data = wintypes.read_bytes()
    except OSError:
        return False
    return any(n.encode("utf-16-le") in data for n in ("WinMetadata", "WinMetaData"))


def unlisted_route(proc_root, prefix: str, url: str) -> tuple[dict | None, str]:
    """A route to Affinity running in a prefix the manager does not list,
    when its loader recorded this very sign-in, and why not otherwise."""
    wanted = exchange_id(url)
    if not wanted or wanted not in waiting_for(prefix):
        return None, "its loader did not record this sign-in"
    if not has_facades(prefix):
        return None, ".NET's WinRT facades are missing there"
    for where, as_set, _, exe, env in _affinity_processes(proc_root):
        if where != prefix:
            continue
        root = _wine_root(exe)
        if root is None:
            return None, "the Wine running it could not be found"
        if not _wine_takes_sign_in(root):
            return None, "its Wine cannot take the Canva sign-in"
        launcher = next(iter(sorted(Path(prefix).glob(LAUNCHER))), None)
        if launcher is None:
            return None, "it has no affinity-on-linux.exe to hand the sign-in over"
        keep = {k: v for k, v in env.items() if k.startswith("WINE") or k == "LD_LIBRARY_PATH"}
        keep["WINEPREFIX"] = as_set
        return {"name": as_set, "path": as_set, "argv": [str(root / "bin" / "wine"),
                                                         str(launcher)],
                "env": keep, "sign_in": True}, "Affinity there asked for this sign-in"
    return None, "Affinity is no longer running there"


def has_facades(prefix: str) -> bool:
    return (Path(prefix) / FACADE).is_file()


def exchange_id(url: str) -> str | None:
    """The sign-in's exchange id in an affinity:// link, lower case."""
    try:
        values = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("exchangeId")
    except ValueError:
        return None
    return values[0].strip().lower() if values and values[0].strip() else None


def waiting_for(prefix: str) -> set[str]:
    """The exchange ids Affinity in this prefix recorded as waiting for:
    empty when its loader does not record them."""
    found: set[str] = set()
    for marker in Path(prefix).glob(PENDING):
        try:
            found.update(line.strip().lower() for line in marker.read_text().splitlines()
                         if line.strip())
        except OSError:
            continue
    return found


def choose(routes: dict, running: dict[str, float], url: str = "") -> tuple[dict | None, str]:
    """The prefix the link goes to, and why, in words for the log or the user."""
    by_path = {liveness._realpath(r.get("path", "")): r for r in routes["prefixes"]
               if isinstance(r, dict) and r.get("path") and r.get("argv")}
    mine = {p: t for p, t in running.items() if p in by_path}
    takers = {p: t for p, t in mine.items() if by_path[p].get("sign_in")}
    ready = {p: t for p, t in takers.items() if has_facades(p)}
    if ready:
        wanted = exchange_id(url)
        recorded = {p: waiting_for(p) for p in ready}
        asked = [p for p in ready if wanted and wanted in recorded[p]]
        if asked:
            return by_path[asked[0]], "Affinity there asked for this sign-in"
        # A prefix that recorded what it waits for, and it is not this, would
        # drop the link: only the others can have asked.
        possible = {p: t for p, t in ready.items() if not wanted or not recorded[p]}
        if not possible:
            return None, ("This sign-in is from an earlier attempt, or from an Affinity that has "
                          "closed since, so Affinity would ignore it. In Affinity, choose Log in "
                          "again and finish in the browser tab that opens.")
        if len(possible) == 1:
            return by_path[next(iter(possible))], "Affinity is running there"
        newest = max(possible, key=lambda p: possible[p])
        return by_path[newest], ("Affinity is running in more than one prefix, and their loaders "
                                 "do not say which one asked; this one started last")
    if takers:
        names = ", ".join(sorted(by_path[p].get("name", p) for p in takers))
        return None, (f"Affinity in {names} cannot take the Canva sign-in: .NET's WinRT facades "
                      "are missing there. Close Affinity, check that prefix in the manager and "
                      "install the .NET WinRT facades row, then sign in again.")
    if mine:
        names = ", ".join(sorted(by_path[p].get("name", p) for p in mine))
        return None, (f"Affinity is running in {names}, whose Wine cannot take the Canva "
                      "sign-in. Change Wine there, or sign in from another prefix.")
    others = sorted(p for p in running if p not in by_path)
    if others:
        return None, (f"Affinity is running in {', '.join(others)}, which the manager does "
                      "not list, so the sign-in cannot reach it. For an AppImage, start it from "
                      "the manager, or once with --manage make-default; for any other prefix, "
                      "add it with Find prefixes. Then sign in again.")
    return None, ("Affinity is not running, so this sign-in cannot finish: Affinity takes it "
                  "only in the window where Log in was chosen. Start Affinity, then sign in again.")


def _log(folder: Path, line: str) -> None:
    path = folder / LOG
    try:
        lines = path.read_text().splitlines()[-(LOG_KEEP - 1):] if path.is_file() else []
        lines.append(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {line}")
        path.write_text("\n".join(lines) + "\n")
    except OSError:
        pass


def _notify(text: str) -> None:
    tool = shutil.which("notify-send")
    if tool:
        try:
            subprocess.run([tool, "--app-name=Affinity on Linux Manager",
                            "Affinity sign-in", text], timeout=10, check=False,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            pass


def hand(route: dict, url: str, popen=subprocess.Popen) -> None:
    """Start the prefix's launch command with the link; its launcher hands the
    link to the running Affinity."""
    env = dict(os.environ)
    env.update({str(k): str(v) for k, v in (route.get("env") or {}).items()})
    popen([str(a) for a in route["argv"]] + [url], env=env, cwd=route.get("path") or None,
          stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
          start_new_session=True)


def main(argv=None, folder: Path | None = None, proc_root="/proc", popen=subprocess.Popen,
         notify=_notify) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    folder = folder or Path(__file__).resolve().parent
    url = args[0] if args else ""
    if not url.startswith(SCHEME) or not 20 < len(url) < 8192:
        _log(folder, f"ignored: not a sign-in link ({len(url)} characters)")
        return 2
    routes, running = load_routes(folder), running_affinity(proc_root)
    route, why = choose(routes, running, url)
    if route is None:
        # Affinity in a prefix nobody listed takes it only if it asked for it.
        listed = {liveness._realpath(r["path"]) for r in routes["prefixes"] if _is_route(r)}
        tried = []
        for prefix in sorted(p for p in running if p not in listed):
            found, reason = unlisted_route(proc_root, prefix, url)
            if found is not None:
                route, why = found, reason
                break
            tried.append(f"{prefix}: {reason}")
        if route is None and tried:
            _log(folder, "not listed, so not handed: " + "; ".join(tried))
    if route is None:
        _log(folder, f"not handed ({len(url)} characters): {why}")
        notify(why)
        return 1
    try:
        hand(route, url, popen)
    except OSError as exc:
        _log(folder, f"could not start {route.get('name')}: {exc}")
        notify(f"Could not hand the sign-in to {route.get('name')}: {exc}")
        return 1
    _log(folder, f"handed a {len(url)}-character link to {route.get('name')}: {why}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
