"""The checks behind "Check this prefix": is each piece there and right?

Each component here answers status() by reading files and the registry --
never by starting Wine, never by touching the network, never by writing. That
makes the check instant, safe on a prefix that is running (Wine rewrites its
registry files when it stops, so a value changed in the last few seconds may
not be on disk yet; nothing worse), and safe on the user's real prefixes.

install() sets a component up or puts it right. The few that have none (the
interface size, the GPU, the sign-in, OpenCL, the menu) are changed through
their row's own choices, or by the user; their rows say what to do.

What the states mean here:
  OK        present and right
  OUTDATED  present and working, but something better is on offer: a newer
            pinned version, or a setting that no longer matches the desktop.
            Offered to the user, never done behind his back.
  MISSING   not there
  BROKEN    there but wrong: not the pinned file, a shadowing leftover, a
            dangling link. Repair puts it right.
  UNKNOWN   cannot tell
"""

from __future__ import annotations

import dataclasses
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Collection
from dataclasses import dataclass
from pathlib import Path

from .. import (
    affinityupdate,
    commands,
    gpus,
    hostlibs,
    hosttools,
    liveness,
    probe,
    regfile,
    release,
    renderer,
)
from ..winename import shown, titled
from . import affinity_setup, prefetch, store, webview2, winerun
from . import catalog as catalog_mod
from .engine import Choice, Context, InstallError, State, Status, download_note

# ── reading a prefix ─────────────────────────────────────────────────────────


def _reg(prefix: Path, hive: str, key: str) -> dict[str, str]:
    """{value name: data as written}, names without their quotes."""
    out = {}
    for name, entry in regfile.read_values(prefix / hive, key).items():
        data = entry.split("=", 1)[1].strip() if "=" in entry else ""
        out[name.strip('"')] = data
    return out


def _string(data: str | None) -> str | None:
    if data and data.startswith('"') and data.endswith('"'):
        return regfile.unescape(data[1:-1])
    return None


def _dword(data: str | None) -> int | None:
    m = re.fullmatch(r"dword:([0-9a-fA-F]{8})", data or "")
    return int(m[1], 16) if m else None


def _sha(path: Path) -> str | None:
    try:
        return store.sha256_of(path)
    except OSError:
        return None


def winetricks_log(prefix: Path) -> set[str]:
    try:
        return {line.strip() for line in (prefix / "winetricks.log").read_text(
            encoding="utf-8", errors="replace").splitlines() if line.strip()}
    except OSError:
        return set()


def _cat(ctx: Context) -> catalog_mod.Catalog:
    cat = ctx.options.get("catalog")
    if not isinstance(cat, catalog_mod.Catalog):
        cat = catalog_mod.load()
        ctx.options["catalog"] = cat
    return cat


def _path_option(ctx: Context, name: str) -> Path | None:
    value = ctx.options.get(name)
    return Path(value) if isinstance(value, (str, Path)) else None


def _base(ctx: Context) -> Path | None:
    return _path_option(ctx, "base")


# ── changing a prefix ────────────────────────────────────────────────────────


def require_quiet(prefix: Path) -> None:
    """Nothing of Wine may run in a prefix being changed: the wineserver
    writes the registry back from memory when it exits, over any edit, and a
    running Affinity holds the files being replaced."""
    scan = liveness.scan(prefix)
    if scan.state != liveness.QUIET:
        raise InstallError(f"Something is running in this prefix ({scan.summary()}). "
                           "Close Affinity, and wait for Wine to finish, then try again.")


def _piece(ctx: Context, kind: str) -> Path:
    """A pinned piece, unpacked in the store (downloaded the first time)."""
    art = _cat(ctx)[kind]
    ctx.log(f"Getting {art.file_name} ({art.version})")
    return _piece_artifact(ctx, art)


def _winetricks(ctx: Context, *verbs: str,
                installed: Callable[[str], bool] | None = None) -> None:
    """installed(verb) says whether the verb's files are in the prefix, for
    a verb winetricks reports failed (see winerun.winetricks)."""
    require_quiet(ctx.prefix)
    script = _piece(ctx, "winetricks") / "winetricks"
    for verb in verbs:
        check = (lambda v=verb: installed(v)) if installed is not None else None
        winerun.winetricks(ctx, verb, script, installed=check)


def _place(source: Path, dest: Path) -> None:
    """Copy one file into the prefix, writable: the store's copy is read-only,
    and Affinity's own updater must be able to replace what lands beside it."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".aolm-new")
    shutil.copyfile(source, tmp)
    tmp.chmod(0o644)
    tmp.replace(dest)


# ── the components ───────────────────────────────────────────────────────────


@dataclass
class Check:
    key: str
    title: str
    summary: str
    details: str = ""
    requires: tuple[str, ...] = ()
    needs_interaction: bool = False
    group: str = ""          # the heading it sits under in the panel
    # Affinity works without it, so a failure on the way through an install
    # is logged and the install carries on (decision 7: WebView2); its row
    # shows it missing, with the button to try again.
    carries_on: bool = False

    def status(self, ctx: Context) -> Status:
        raise NotImplementedError

    def install(self, ctx: Context) -> None:
        raise InstallError(f"{self.title} is not set up by the manager: its row says what to do.")

    def action_label(self, status: Status) -> str | None:
        """The panel button's word, when the state's own (Update, Install,
        Repair) would mislead."""
        return None

    def choices(self, status: Status) -> list[Choice]:
        """The component's own choices, offered on its row; worked out from
        the status alone, so the panel can build them without reading the
        prefix again."""
        return []

    def choices_label(self, status: Status) -> str:
        """The word on the button whose menu holds the choices."""
        return "Change"

    def choose(self, ctx: Context, key: str, payload: object) -> list[str]:
        """Carry out one of choices(); what was done, in lines."""
        raise InstallError(f"{self.title} has no choice {key!r}.")


SHARED = "shared"


class WineCheck(Check):
    """The Wine build a prefix runs, its in-place revision update, and Change
    Wine (decision 17): any build in the table, in place or on a copy, with
    Undo back to the one before."""

    def status(self, ctx: Context) -> Status:
        st = self._status(ctx)
        try:
            st.values.update(self._facts(ctx))
        except (OSError, InstallError):
            pass
        return st

    def _facts(self, ctx: Context) -> dict:
        """What Change Wine is offered from: the build in use, whether the
        link can be changed at all, the table, and the build before."""
        prefix, cat = ctx.prefix, _cat(ctx)
        link = store.wine_link(prefix)
        changeable = link is not None and link.is_symlink()
        current = None
        if link is not None and (link.resolve() / "bin" / "wine").is_file():
            build_id = store.linked_build(prefix, _base(ctx))
            build = cat.wine_by_id(build_id) if build_id else cat.identify_wine(
                lambda rel: _sha(link.resolve() / rel))
            current = build.id if build else build_id
        previous = _manager_note(prefix, PREVIOUS_WINE_BUILD) or None
        previous_path = _manager_note(prefix, PREVIOUS_WINE) or None
        if previous is None and previous_path:
            previous = Path(previous_path).name
        return {"changeable": changeable, "current": current, "previous": previous,
                "builds": [(w.id, w.version, w.revision, w.recommended, w.testing)
                           for w in cat.wine]}

    def choices(self, status: Status) -> list[Choice]:
        v = status.values
        if not v.get("changeable") or not v.get("builds"):
            return []
        current = next((b for b in v["builds"] if b[0] == v.get("current")), None)
        out = []
        # Newest first: the catalog's own order mixed versions, and 11.21 sat
        # where a 12 was expected (2026-12-07).
        builds = sorted(v["builds"], key=lambda b: (wine_version_key(b[1]), b[2]), reverse=True)
        for build_id, version, revision, recommended, testing in builds:
            if current is None:
                kind = "version"
            elif build_id == current[0]:
                kind = "same"
            elif version == current[1] and revision > current[2]:
                kind = "revision"
            else:
                kind = "version"        # another Wine version, or an older revision
            tag = ", recommended" if recommended else ", for testing" if testing else ""
            out.append(Choice(f"{titled(build_id)}{tag}",
                              "build", {"id": build_id, "kind": kind, "from": v.get("current")},
                              checked=kind == "same", enabled=kind != "same"))
        if v.get("previous"):
            out.append(Choice(f"Undo: back to {titled(v['previous'])}", "undo",
                              {"to": v["previous"], "from": v.get("current")},
                              tooltip="Point this prefix at the Wine it ran before the last change"))
        return out

    def choices_label(self, status: Status) -> str:
        return "Change Wine"

    def choose(self, ctx: Context, key: str, payload: object) -> list[str]:
        if key == "build" and isinstance(payload, dict) and isinstance(payload.get("id"), str):
            return change_wine(ctx, payload["id"])
        if key == "undo":
            return undo_wine(ctx)
        return super().choose(ctx, key, payload)

    def _status(self, ctx: Context) -> Status:
        prefix, cat = ctx.prefix, _cat(ctx)
        link = store.wine_link(prefix)
        if link is None:
            return Status(State.MISSING, "no Wine build linked to this prefix")
        # The stock installer unpacks Wine into a real folder of the link's
        # name. install() leaves such a folder alone, so nothing is offered.
        folder = not link.is_symlink()
        target = link.resolve()
        if not (target / "bin" / "wine").is_file():
            if folder:
                return Status(State.BROKEN, f"{link.name} in this prefix is a folder, not a link, "
                              "and holds no Wine; the manager leaves it alone", action=False)
            return Status(State.BROKEN, f"the Wine link points at {target}, which is not there")
        build_id = store.linked_build(prefix, _base(ctx))
        build = cat.wine_by_id(build_id) if build_id else None
        shared = build_id is not None
        if build is None and not shared:
            build = cat.identify_wine(lambda rel: _sha(target / rel))
        where = "shared" if shared else ("its own folder" if folder else "its own copy")
        if build is None:
            m = re.search(r"(\d+\.\d+)", target.name)
            version = m[1] if m else target.name
            label = titled(build_id) if shared else f"Wine {version}, a build this manager does not list"
        else:
            label = titled(build.id)
        # What an update would actually do, asked of the code that does it.
        try:
            goal = self._target(ctx)
        except InstallError:
            goal = None
        if folder:
            if build is not None and goal is not None and goal.id == build.id:
                return Status(State.OK, f"{label} ({where})")
            return Status(State.OUTDATED, f"{label} ({where}); the manager does not change "
                          "a Wine folder the old installer unpacked", action=False)
        if goal is None:
            rec = cat.recommended_wine()
            return Status(State.OUTDATED, f"{label} ({where}); to move to {titled(rec.id)}, use "
                          "Change Wine, which changes a copy unless you say otherwise", action=False)
        if build is None or goal.id != build.id:
            return Status(State.OUTDATED, f"{label} ({where})",
                          available=shown(goal.id) + (", for testing" if goal.testing else ""))
        if not shared:
            # The same build the store has: sharing it frees this copy (about
            # 800 MB) and changes nothing about how Wine runs.
            return Status(State.OUTDATED, f"{label} (its own copy)",
                          available=f"{shown(build.id)}, {SHARED}")
        rec = cat.recommended_wine()
        hint = "" if build.id == rec.id else f"; {shown(rec.id)} is recommended"
        return Status(State.OK, f"{label} ({where}){hint}")

    def action_label(self, status: Status) -> str | None:
        if status.available and status.available.endswith(SHARED):
            return "Share"
        return None

    def _target(self, ctx: Context) -> catalog_mod.WineBuild:
        """The build an install or update moves this prefix to. A newer
        revision of the same Wine version is an in-place update; a different
        version is Change Wine's (change_wine), which the window does on a copy
        unless he says otherwise."""
        cat = _cat(ctx)
        link = store.wine_link(ctx.prefix)
        rec = cat.recommended_wine()
        if link is not None and link.is_symlink() and not (link.resolve() / "bin" / "wine").is_file():
            # A dangling link still says which Wine the prefix ran: repair it
            # to that build, not to the recommended one, which may be another
            # version (R82).
            name = Path(os.readlink(link)).name
            build = cat.wine_by_id(name)
            if build is not None:
                return cat.newer_revision(build) or build
            return self._same_version(cat, name, rec)
        if link is None or not (link.resolve() / "bin" / "wine").is_file():
            chosen = ctx.options.get("wine_build")       # the detailed install's choice
            if isinstance(chosen, str):
                build = cat.wine_by_id(chosen)
                if build is None:
                    raise InstallError(f"{titled(chosen)} is not in this manager's list.")
                return build
            return rec
        target = link.resolve()
        build_id = store.linked_build(ctx.prefix, _base(ctx))
        build = cat.wine_by_id(build_id) if build_id else cat.identify_wine(lambda rel: _sha(target / rel))
        if build is not None:
            return cat.newer_revision(build) or build
        return self._same_version(cat, target.name, rec)

    @staticmethod
    def _same_version(cat, name: str, rec) -> catalog_mod.WineBuild:
        """The newest listed revision of the Wine version a build's folder
        name gives, RC included ("12.0-rc1-r5" is 12.0-rc1, not 12.0), and
        never an older revision than the name's own (R82)."""
        m = re.search(r"(\d+\.\d+(?:-rc\d+)?)(?:-r(\d+))?", name)
        version = m[1] if m else ""
        own = int(m[2]) if m and m[2] else 0
        same = [w for w in cat.wine if w.version == version]
        if same:
            newest = max(same, key=lambda w: w.revision)
            if newest.revision >= own:
                return newest
            raise InstallError(f"This prefix runs Wine {version}-r{own}, newer than any "
                               f"revision in this manager's list (r{newest.revision}); "
                               "it is left as it is.")
        raise InstallError(f"This prefix runs Wine {version or name}; moving it to Wine "
                           f"{rec.version} is a version change. Use Change Wine on the Wine "
                           "row: it changes a copy unless you say otherwise, so this one stays as "
                           "it is to go back to.")

    def install(self, ctx: Context) -> None:
        require_quiet(ctx.prefix)
        build = self._target(ctx)
        hostlibs.require(InstallError, glibc=build.glibc)
        sharing = self.status(ctx).available == f"{shown(build.id)}, {SHARED}"
        ctx.log(f"Getting {titled(build.id)}")
        unpacked = _piece_artifact(ctx, build)
        require_quiet(ctx.prefix)           # again, after the download (R78)
        link = store.wine_link(ctx.prefix) or (ctx.prefix / new_link_name(ctx.prefix))
        if link.exists() and not link.is_symlink():
            raise InstallError(f"{link.name} in this prefix is a folder, not a link; "
                               "leaving it alone.")
        # A new prefix from the command line has no folder yet (the window's
        # install makes it first): found running the setup on clean
        # distributions, 2026-12-15.
        ctx.prefix.mkdir(parents=True, exist_ok=True)
        tmp = link.with_name(link.name + ".aolm-new")
        tmp.unlink(missing_ok=True)
        tmp.symlink_to(unpacked)
        tmp.replace(link)
        ctx.log(f"{link.name} now points to the shared {titled(build.id)}")
        if sharing:
            # The very same build: nothing for wineboot to update. The old
            # copy stays in the prefix until Clean offers it.
            ctx.log("The prefix's own copy of this Wine is no longer used; Clean can remove it")
            return
        update_prefix(ctx, unpacked)


# The Wine a prefix ran before Change Wine, for Undo: the link's old target,
# and its build when the table knew it.
PREVIOUS_WINE = "PreviousWine"
PREVIOUS_WINE_BUILD = "PreviousWineBuild"


def _manager_note(prefix: Path, name: str) -> str | None:
    return _string(_reg(prefix, "user.reg", MANAGER_KEY).get(name))


def _set_manager_notes(prefix: Path, notes: dict[str, str]) -> None:
    quoted = regfile.escape                 # Wine's escapes (R75)
    regfile.set_values(prefix / "user.reg", MANAGER_KEY,
                       {f'"{k}"': f'"{k}"="{quoted(v)}"' for k, v in notes.items()})


def _repoint(link: Path, target: Path) -> None:
    tmp = link.with_name(link.name + ".aolm-new")
    tmp.unlink(missing_ok=True)
    tmp.symlink_to(target)
    tmp.replace(link)


def _changeable_link(ctx: Context) -> Path:
    link = store.wine_link(ctx.prefix)
    if link is None:
        raise InstallError("This prefix has no Wine link to change; install Wine first.")
    if not link.is_symlink():
        raise InstallError(f"{link.name} in this prefix is a folder the old installer unpacked, "
                           "not a link; the manager leaves it alone.")
    return link


# Components whose right state is whatever the Wine build carries, so a
# change of build updates them along with what it repairs.
FOLLOWS_WINE = ("winmetadata",)


def _after_wine_change(ctx: Context, wine_dir: Path, what: str) -> list[str]:
    """wineboot -u under the new Wine, then whatever the checks find the
    change needs (the build-dependent steps), as at install."""
    update_prefix(ctx, wine_dir)
    redone = fix(ctx, None, include_updates=False)
    # What follows the build is no update to ask about: back on a build that
    # ships its own Windows.winmd, the third-party copy the other build
    # needed would otherwise stay, offered as an update.
    stale = [c.key for c in components()
             if c.key in FOLLOWS_WINE and c.status(ctx).state is State.OUTDATED]
    if stale:
        redone += fix(ctx, stale)
    out = [what]
    if redone:
        out.append("Set up again for it: " + ", ".join(c.title for c, _before, _after in redone))
    return out


def change_wine(ctx: Context, build_id: str) -> list[str]:
    """Point the prefix at another build from the table, in place (decision
    17). The build before is noted for Undo; it stays in the store until
    Clean."""
    require_quiet(ctx.prefix)
    cat = _cat(ctx)
    build = cat.wine_by_id(build_id)
    if build is None:
        raise InstallError(f"{titled(build_id)} is not in this manager's list.")
    problem = hostlibs.glibc_problem(hostlibs._RUNNING, build.glibc)
    if problem:
        raise InstallError(problem)
    link = _changeable_link(ctx)
    old_target = link.resolve()
    old_id = store.linked_build(ctx.prefix, _base(ctx))
    if old_id == build.id:
        return [f"This prefix already runs {titled(build.id)}."]
    ctx.log(f"Getting {titled(build.id)}")
    unpacked = _piece_artifact(ctx, build)
    require_quiet(ctx.prefix)               # again, after the download (R78)
    _set_manager_notes(ctx.prefix, {PREVIOUS_WINE: str(old_target), PREVIOUS_WINE_BUILD: old_id or ""})
    _repoint(link, unpacked)
    ctx.log(f"{link.name} now points to {titled(build.id)}")
    return _after_wine_change(ctx, unpacked, f"Wine changed from {old_id or old_target.name} to {build.id}.")


def undo_wine(ctx: Context) -> list[str]:
    """Back to the Wine before the last change; the one undone becomes the
    one Undo goes back to."""
    require_quiet(ctx.prefix)
    link = _changeable_link(ctx)
    previous = _manager_note(ctx.prefix, PREVIOUS_WINE)
    previous_id = _manager_note(ctx.prefix, PREVIOUS_WINE_BUILD) or None
    if not previous:
        raise InstallError("There is no earlier Wine to go back to.")
    target = Path(previous)
    if not (target / "bin" / "wine").is_file():
        build = _cat(ctx).wine_by_id(previous_id) if previous_id else None
        if build is None:
            raise InstallError(f"The Wine this prefix ran before ({previous}) is gone, and this "
                               "manager's list does not have it to fetch again.")
        target = _piece_artifact(ctx, build)       # Clean removed it: fetch it again
    require_quiet(ctx.prefix)               # again, after any download (R78)
    old_target = link.resolve()
    old_id = store.linked_build(ctx.prefix, _base(ctx))
    _set_manager_notes(ctx.prefix, {PREVIOUS_WINE: str(old_target), PREVIOUS_WINE_BUILD: old_id or ""})
    _repoint(link, target)
    back = previous_id or target.name
    ctx.log(f"{link.name} points back to {titled(back)}")
    return _after_wine_change(ctx, target, f"Back to {titled(back)}, from {shown(old_id or old_target.name)}.")


def wine_version_key(version: str) -> tuple:
    """"12.0-rc1" < "12.0" < "12.0.1": numbers first; a release candidate
    sorts before the release it leads to."""
    m = re.match(r"(\d+(?:\.\d+)*)(?:-rc(\d+))?", version or "")
    if not m:
        return ((), 0, 0)
    nums = tuple(int(n) for n in m[1].split("."))
    return (nums, 0 if m[2] else 1, int(m[2] or 0))


def new_link_name(prefix: Path) -> str:
    """The name for a Wine link a prefix has lost. A prefix the old installer
    made (it holds an ElementalWarrior-wine-* folder) gets the old name back,
    because its menu entries and launchers run <prefix>/ElementalWarriorWine;
    any other gets the new one."""
    if any(Path(prefix).glob("ElementalWarrior-wine-*")):
        return store.WINE_LINKS[1]
    return store.WINE_LINKS[0]


def _piece_artifact(ctx: Context, art) -> Path:
    fetch = ctx.options.get("fetch")
    name = titled(art.id) if art.kind == "wine" else art.file_name
    progress = download_note(ctx, name)
    try:
        if callable(fetch):
            return store.unpack(art, progress, fetch=fetch, base=_base(ctx))
        return store.unpack(art, progress, base=_base(ctx))
    except store.StoreError as exc:
        raise InstallError(str(exc)) from exc
    finally:
        ctx.note("")


WINEBOOT_TIMEOUT = 600


def wine_env(prefix: Path) -> dict[str, str]:
    env = dict(os.environ)
    env.update(WINEPREFIX=str(prefix), WINEDEBUG="-all",
               # No host menu entries or file types from Wine's own menu builder,
               # and no Mono or Gecko download dialog: on a system without
               # wine-mono it waits, unseen, until wineboot's timeout. .NET 4.8
               # replaces Mono anyway, as the old installer's overrides knew.
               WINEDLLOVERRIDES="winemenubuilder.exe=d;mscoree=;mshtml=",
               # Our builds (patch 0148) then skip "The Wine configuration is
               # being updated", which popped up over the manager (R28).
               WINEBOOT_HIDE_DIALOG="1")
    return env


def update_prefix(ctx: Context, wine_dir: Path) -> None:
    """wineboot -u under the new Wine, then wait for its wineserver to exit,
    so the registry is on disk before anything reads it. Doing this here
    rather than leaving it to Affinity's next start means the files wineboot
    restores (Wine's shadowing .winmd files) are moved aside now, not found
    broken later."""
    run = ctx.options.get("run")
    runner = run if callable(run) else subprocess.run
    env = wine_env(ctx.prefix)
    require_quiet(ctx.prefix)               # wineboot ends what runs there (R78)
    ctx.log("Updating the prefix for this Wine (wineboot)")
    try:
        runner([str(wine_dir / "bin" / "wine"), "wineboot", "-u"], env=env,
               timeout=WINEBOOT_TIMEOUT, check=True, capture_output=True)
        runner([str(wine_dir / "bin" / "wineserver"), "-w"], env=env,
               timeout=WINEBOOT_TIMEOUT, check=False, capture_output=True)
    except (OSError, subprocess.SubprocessError) as exc:
        raise InstallError(f"wineboot did not finish: {exc}") from exc
    if (metadata_folder(ctx.prefix) / "Windows.winmd").is_file():
        merge_metadata_folders(ctx)
        moved = move_shadows_aside(metadata_folder(ctx.prefix))
        if moved:
            ctx.log(f"Moved aside the {moved} winmd files wineboot put back")


def is_wine_builtin(path: Path) -> bool:
    """Wine's own placeholder DLLs carry "Wine builtin DLL" in the DOS stub."""
    try:
        with open(path, "rb") as f:
            return b"Wine builtin DLL" in f.read(256)
    except OSError:
        return False


class DotNetCheck(Check):
    """Microsoft's .NET 4.8, not wine-mono. wine-mono writes the same NDP v4
    "Release" value (4.8.1's, measured on a fresh 11.22 prefix), so the
    registry alone cannot tell them apart; Microsoft's clr.dll can."""
    RELEASE_48 = 528040          # NDP v4 Full "Release" for .NET Framework 4.8

    def status(self, ctx: Context) -> Status:
        clr = ctx.prefix / "drive_c/windows/Microsoft.NET/Framework64/v4.0.30319/clr.dll"
        if not clr.is_file() or is_wine_builtin(clr):
            return Status(State.MISSING, ".NET Framework 4.8 is not installed (only Wine's mono)")
        release = _dword(_reg(ctx.prefix, "system.reg",
                              r"Software\\Microsoft\\NET Framework Setup\\NDP\\v4\\Full").get("Release"))
        if release is not None and release < self.RELEASE_48:
            return Status(State.BROKEN, f".NET Framework older than 4.8 (release {release})")
        return Status(State.OK, ".NET Framework 4.8")

    def install(self, ctx: Context) -> None:
        # winetricks' dotnet48 leaves the prefix on Windows 7 (measured on
        # 11.22): put back the Windows 11 it had.
        winver = WindowsVersionCheck("winver", "", "")
        was_right = winver.status(ctx).state is State.OK
        # Go by what is in the prefix, not by winetricks' exit: .NET can be
        # complete while its setup reports an error (the old installer's
        # _configure_wine_component, queue O5).
        _winetricks(ctx, "dotnet48", installed=lambda _v: self.status(ctx).state is State.OK)
        if was_right and winver.status(ctx).state is not State.OK:
            winver.install(ctx)
            ctx.log("Set the Windows version back to Windows 11 after .NET")


# What winetricks' vcrun2022 writes into DllOverrides (load_vcrun2022 in the
# pinned winetricks 20260125: w_override_dlls native,builtin, the second call
# 64-bit only), and the part of it Affinity uses (decision 5). Serif ships
# Microsoft's runtime beside Affinity.exe (vcruntime140, vcruntime140_1,
# msvcp140, concrt140 and the rest), but without a native-first override Wine
# loads its own builtins instead: measured on a clone without the overrides
# (T9), they came from the Wine build. With them, the copies in Affinity's
# folder are loaded. The asterisk makes the override hold for a load by full
# path too, as winetricks writes it.
VC_RUNTIME_DLLS = ("concrt140", "msvcp140", "msvcp140_1", "msvcp140_2", "msvcp140_atomic_wait",
                   "msvcp140_codecvt_ids", "vcamp140", "vccorlib140", "vcomp140", "vcruntime140",
                   "vcruntime140_1")
VC_RUNTIME_OVERRIDES = {f'"*{d}"': f'"*{d}"="native,builtin"' for d in VC_RUNTIME_DLLS}


def vc_runtime_installed(prefix: Path) -> bool:
    """Microsoft's runtime installed into system32 by vc_redist (winetricks'
    vcrun2022, in prefixes made before decision 5's change). Its installer
    leaves Wine's msvcp140.dll in place (Wine's carries a higher version
    number); vcruntime140.dll is the file it does put in, so that one tells."""
    dll = prefix / "drive_c" / "windows" / "system32" / "vcruntime140.dll"
    return dll.is_file() and not is_wine_builtin(dll)


def missing_vc_overrides(prefix: Path) -> list[str]:
    """The runtime DLLs with no native-first override, with or without the
    asterisk."""
    ov = _overrides(prefix)
    return [d for d in VC_RUNTIME_DLLS
            if not (ov.get(f"*{d}", "").startswith("native") or ov.get(d, "").startswith("native"))]


class VcRuntimeCheck(Check):
    """Microsoft's C++ runtime: the copies Serif ships beside Affinity.exe,
    used through native-first overrides. Nothing is installed into system32
    any more (decision 5): vc_redist was the step that hung once (I1), and
    Affinity loads the runtime from its own folder. A prefix that has the
    real runtime installed is left as it is."""

    def status(self, ctx: Context) -> Status:
        if vc_runtime_installed(ctx.prefix):
            return Status(State.OK, "Visual C++ 2022 runtime installed")
        missing = missing_vc_overrides(ctx.prefix)
        if len(missing) == len(VC_RUNTIME_DLLS):
            return Status(State.MISSING, "the C++ runtime overrides are not set, so Wine's own "
                          "runtime is used instead of the copies beside Affinity.exe")
        if missing:
            return Status(State.BROKEN, f"{len(missing)} of {len(VC_RUNTIME_DLLS)} C++ runtime "
                          "overrides are not set: " + ", ".join(missing[:3])
                          + (" …" if len(missing) > 3 else ""))
        return Status(State.OK, "Microsoft's C++ runtime beside Affinity.exe, native first")

    def install(self, ctx: Context) -> None:
        """The overrides alone, written straight into user.reg: no vc_redist."""
        require_quiet(ctx.prefix)
        if not (ctx.prefix / "user.reg").is_file():
            raise InstallError("Wine has not made this prefix yet.")
        changed = regfile.set_values(ctx.prefix / "user.reg", r"Software\\Wine\\DllOverrides",
                                     VC_RUNTIME_OVERRIDES)
        if changed:
            ctx.log(f"Set {len(changed)} C++ runtime override(s) to native first, so Affinity "
                    "uses Microsoft's runtime from its own folder")


# The registrations the installer's font step writes: (name in the Fonts key, file).
CORE_FONTS = (
    ("Andale Mono", "andalemo.ttf"), ("Arial", "arial.ttf"), ("Arial Bold", "arialbd.ttf"),
    ("Arial Bold Italic", "arialbi.ttf"), ("Arial Italic", "ariali.ttf"),
    ("Arial Black", "ariblk.ttf"), ("Comic Sans MS", "comic.ttf"),
    ("Comic Sans MS Bold", "comicbd.ttf"), ("Courier New", "cour.ttf"),
    ("Courier New Bold", "courbd.ttf"), ("Courier New Bold Italic", "courbi.ttf"),
    ("Courier New Italic", "couri.ttf"), ("Georgia", "georgia.ttf"),
    ("Georgia Bold", "georgiab.ttf"), ("Georgia Italic", "georgiai.ttf"),
    ("Georgia Bold Italic", "georgiaz.ttf"), ("Impact", "impact.ttf"),
    ("Times New Roman", "times.ttf"), ("Times New Roman Bold", "timesbd.ttf"),
    ("Times New Roman Bold Italic", "timesbi.ttf"), ("Times New Roman Italic", "timesi.ttf"),
    ("Trebuchet MS", "trebuc.ttf"), ("Trebuchet MS Bold", "trebucbd.ttf"),
    ("Trebuchet MS Bold Italic", "trebucbi.ttf"), ("Trebuchet MS Italic", "trebucit.ttf"),
    ("Verdana", "verdana.ttf"), ("Verdana Bold", "verdanab.ttf"),
    ("Verdana Bold Italic", "verdanaz.ttf"), ("Verdana Italic", "verdanai.ttf"),
    ("Webdings", "webdings.ttf"), ("Tahoma", "tahoma.ttf"), ("Tahoma Bold", "tahomabd.ttf"),
)


# Wine has none of the Segoe faces Affinity's interface asks for. Segoe UI
# is asked for by parts of the interface (the export preset names); without
# a stand-in Wine picks a face from the host's own fonts, which differs per
# machine, and a damaged one drew the presets' hyphens as boxes (queue O14).
# Tahoma is what the rest of the interface uses. Segoe UI Symbol is where
# WPF looks for characters Tahoma lacks; without it the arrows in the
# Auto-Correct list (← → ↔) are boxes. Arial, a core font, has them.
FONT_REPLACEMENTS_KEY = r"Software\\Wine\\Fonts\\Replacements"
FONT_REPLACEMENTS = {"Segoe UI": "Tahoma", "Segoe UI Symbol": "Arial"}
# How each real font's files start, for a prefix that has the real one.
_REAL_FONT_FILES = {"Segoe UI": "segoeui", "Segoe UI Symbol": "seguisym"}


def missing_replacements(prefix: Path) -> list[str]:
    """The stand-ins not set, skipping a font the prefix really has."""
    have = _reg(prefix, "user.reg", FONT_REPLACEMENTS_KEY)
    fonts_dir = prefix / "drive_c" / "windows" / "Fonts"
    files = [f.name.lower() for f in fonts_dir.iterdir()] if fonts_dir.is_dir() else []
    return [name for name, face in FONT_REPLACEMENTS.items()
            if _string(have.get(name)) != face
            and not any(f.startswith(_REAL_FONT_FILES[name]) for f in files)]


class FontsCheck(Check):
    def status(self, ctx: Context) -> Status:
        regs = _reg(ctx.prefix, "system.reg", regfile.FONTS_KEY)
        fonts_dir = ctx.prefix / "drive_c" / "windows" / "Fonts"
        missing = [name for name, file in CORE_FONTS
                   if f"{name} (TrueType)" not in regs or not (fonts_dir / file).is_file()]
        foreign = regfile.other_wines_fonts(ctx.prefix)
        if foreign:
            return Status(State.BROKEN, "fonts registered from another Wine's folder: "
                          + ", ".join(sorted(foreign)[:3]) + (" …" if len(foreign) > 3 else ""))
        if len(missing) == len(CORE_FONTS):
            return Status(State.MISSING, "the core fonts are not installed")
        if missing:
            return Status(State.BROKEN, f"{len(missing)} of {len(CORE_FONTS)} core fonts not "
                          "registered, e.g. " + ", ".join(missing[:3]))
        loose = regfile.unregistered_font_files(
            ctx.prefix, {file: name for name, file in CORE_FONTS})
        if loose:
            return Status(State.BROKEN, f"{len(loose)} font file(s) in windows\\Fonts not registered "
                          "in both Fonts keys, e.g. " + ", ".join(f.name for f in loose[:3]))
        stand_in = missing_replacements(ctx.prefix)
        if stand_in:
            return Status(State.BROKEN, f"{stand_in[0]} has no stand-in font, so some of "
                          "Affinity's labels use whatever font Wine finds")
        return Status(State.OK, f"all {len(CORE_FONTS)} core fonts registered")

    def install(self, ctx: Context) -> None:
        """Remove registrations that name another Wine's font folder (the
        system Wine's Yahei is the known one: it turns bold interface text
        into the wrong face), then register the core fonts whose files are
        there, getting the files with winetricks first when they are not."""
        require_quiet(ctx.prefix)
        gone = regfile.remove_other_wines_fonts(ctx.prefix)
        if gone:
            ctx.log("Removed font registrations from another Wine's folder: " + ", ".join(gone))
        fonts_dir = ctx.prefix / "drive_c" / "windows" / "Fonts"
        if any(not (fonts_dir / file).is_file() for _, file in CORE_FONTS):
            self._get_files(ctx, fonts_dir)
        on_disk = {f'"{name} (TrueType)"': f'"{name} (TrueType)"="{file}"\n'
                   for name, file in CORE_FONTS if (fonts_dir / file).is_file()}
        if not on_disk:
            raise InstallError("The core font files are not in the prefix.")
        for note in regfile.add_font_registrations(ctx.prefix, {"system.reg": on_disk}):
            ctx.log(note)
        # Every font file there, in both 64-bit keys, as the old repair did
        # (R5): the core ones under the names above, others by their own.
        for note in regfile.register_every_font(
                ctx.prefix, {file: name for name, file in CORE_FONTS}):
            ctx.log(note)
        stand_in = missing_replacements(ctx.prefix)
        if stand_in and (ctx.prefix / "user.reg").is_file():
            regfile.set_values(ctx.prefix / "user.reg", FONT_REPLACEMENTS_KEY,
                               {f'"{n}"': f'"{n}"="{FONT_REPLACEMENTS[n]}"' for n in stand_in})
            ctx.log("Set " + ", ".join(f"{FONT_REPLACEMENTS[n]} for {n}" for n in stand_in))

    @staticmethod
    def _get_files(ctx: Context, fonts_dir: Path) -> None:
        """Microsoft's installers from our mirror, then their origin, unpacked
        directly (queue R12); winetricks only when that cannot be done."""
        from . import corefonts
        wanted = {file for _, file in CORE_FONTS if not (fonts_dir / file).is_file()}
        packages = tuple(p for p in _cat(ctx).fonts if wanted & set(p.fonts))
        if packages:
            try:
                placed = corefonts.install(ctx, packages, fonts_dir)
                corefonts.record(ctx.prefix, packages)
                ctx.log(f"Installed {len(placed)} core font files directly")
                return
            except corefonts.Unavailable as exc:
                ctx.log(f"The core fonts could not be installed directly ({exc}); using winetricks")
        files = {"corefonts": [f for _, f in CORE_FONTS if not f.startswith("tahoma")],
                 "tahoma": ["tahoma.ttf", "tahomabd.ttf"]}
        _winetricks(ctx, "corefonts", "tahoma",
                    installed=lambda verb: all((fonts_dir / f).is_file() for f in files[verb]))


WIN11_KEYS = (r"Software\\Microsoft\\Windows NT\\CurrentVersion",
              r"Software\\Wow6432Node\\Microsoft\\Windows NT\\CurrentVersion")
WIN11_CONTROL_KEY = r"System\\ControlSet001\\Control\\Windows"
WIN11_VALUES = {
    "CSDVersion": '""', "CurrentBuild": '"22000"', "CurrentBuildNumber": '"22000"',
    "CurrentMajorVersionNumber": "dword:0000000a", "CurrentMinorVersionNumber": "dword:00000000",
    "CurrentVersion": '"6.3"', "ProductName": '"Microsoft Windows 11"', "UBR": "dword:0000024c",
}


class WindowsVersionCheck(Check):
    def status(self, ctx: Context) -> Status:
        values = _reg(ctx.prefix, "system.reg", r"Software\\Microsoft\\Windows NT\\CurrentVersion")
        product = _string(values.get("ProductName")) or ""
        build = _string(values.get("CurrentBuild")) or ""
        if not product:
            return Status(State.UNKNOWN, "the Windows version is not recorded")
        if "Windows 11" in product or (build.isdigit() and int(build) >= 22000):
            return Status(State.OK, "Windows 11")
        return Status(State.BROKEN, f"{product}; Affinity is tested on Windows 11")

    def install(self, ctx: Context) -> None:
        """Written straight into system.reg with Wine stopped (decision 13):
        exactly what `winecfg -v win11` changes on Wine 11.22, measured from a
        Windows 10 prefix and from the Windows 7 one dotnet48 leaves."""
        require_quiet(ctx.prefix)
        reg = ctx.prefix / "system.reg"
        if not reg.is_file():
            raise InstallError("The prefix has no system.reg yet; set up Wine first.")
        for key in WIN11_KEYS:
            if not regfile.read_values(reg, key):
                raise InstallError(f"system.reg has no {key} key; set up Wine first.")
        for key in WIN11_KEYS:
            regfile.set_values(reg, key, {f'"{n}"': f'"{n}"={v}' for n, v in WIN11_VALUES.items()})
        regfile.set_values(reg, WIN11_CONTROL_KEY, {'"CSDVersion"': '"CSDVersion"=dword:00000000'})
        ctx.log("Set the Windows version to Windows 11")


class RendererCheck(Check):
    """Wine's renderer: Vulkan, which the manager sets, or OpenGL by choice
    (decision 13). GDI and anything else is not offered: Affinity's drawing
    cannot use it."""

    CHOICES = (("vulkan", "Vulkan (recommended)"), ("gl", "OpenGL"))

    def status(self, ctx: Context) -> Status:
        value = renderer.renderer_setting(ctx.prefix)
        values = {"value": (value or "").lower()}
        if value is None:
            return Status(State.MISSING, "Wine's renderer is not set, so it draws with OpenGL",
                          values=values)
        if value.lower() == "vulkan":
            return Status(State.OK, "Vulkan", values=values)
        if value.lower() == "gl":
            return Status(State.OK, "OpenGL (chosen)", values=values)
        return Status(State.BROKEN, f"renderer {value!r}, which Affinity's drawing cannot use; "
                      "choose Vulkan or OpenGL with Change renderer", action=False, values=values)

    def choices(self, status: Status) -> list[Choice]:
        now = status.values.get("value")
        return [Choice(label, "renderer", value, checked=now == value) for value, label in self.CHOICES]

    def choices_label(self, status: Status) -> str:
        return "Change renderer"

    def choose(self, ctx: Context, key: str, payload: object) -> list[str]:
        if key != "renderer" or payload not in dict(self.CHOICES):
            return super().choose(ctx, key, payload)
        require_quiet(ctx.prefix)
        reg = ctx.prefix / "user.reg"
        if not reg.is_file():
            raise InstallError("The prefix has no user.reg yet; set up Wine first.")
        regfile.set_values(reg, renderer.KEY, {f'"{renderer.VALUE}"': f'"{renderer.VALUE}"="{payload}"'})
        name = dict(self.CHOICES)[str(payload)].split(" (")[0]
        return [f"Wine's renderer is now {name}. It takes effect the next time Affinity starts."]

    def install(self, ctx: Context) -> None:
        """Only a missing setting is put in: "gl" is someone's choice, and a
        value Affinity cannot use is for Change renderer, with the user."""
        require_quiet(ctx.prefix)
        if renderer.renderer_setting(ctx.prefix) is not None:
            raise InstallError("The renderer is set to something unexpected; "
                               "choose one with Change renderer rather than here.")
        reg = ctx.prefix / "user.reg"
        if not reg.is_file():
            raise InstallError("The prefix has no user.reg yet; set up Wine first.")
        regfile.set_values(reg, renderer.KEY, {f'"{renderer.VALUE}"': f'"{renderer.VALUE}"="vulkan"'})
        ctx.log("Set Wine's renderer to Vulkan")


def _pct(dpi: int) -> int:
    return round(dpi * 100 / 96)


class DpiCheck(Check):
    """The interface size, against the desktop's (decision 14).

    The window passes its primary screen's scale as the desktop_scale option.
    A size that differs from the desktop's is advice, never a problem: a
    prefix made by the old installer does not record whether its size was
    chosen, and nagging about a size somebody picked is wrong. Choosing a
    size here records that it was chosen, which quiets the advice; Match
    desktop records that it follows the desktop again."""

    SIZES = (100, 125, 150, 175, 200, 225, 250, 300)

    def status(self, ctx: Context) -> Status:
        dpi = _dword(_reg(ctx.prefix, "user.reg", DPI_KEYS[0]).get("LogPixels")) or 96
        how = _string(_reg(ctx.prefix, "user.reg", MANAGER_KEY).get(SIZE_MARK))
        scale = ctx.options.get("desktop_scale")
        want = desktop_dpi(float(scale)) if isinstance(scale, (int, float)) and scale > 0 else None
        values = {"dpi": dpi, "desktop": want, "chosen": how == "chosen"}
        if how == "chosen":
            return Status(State.OK, f"interface at {_pct(dpi)}%, chosen here", values=values)
        if want is None or want == dpi:
            return Status(State.OK, f"interface at {_pct(dpi)}%"
                          + (", as the desktop" if want else ""), values=values)
        return Status(State.OK, f"interface at {_pct(dpi)}%; the desktop is at {_pct(want)}%",
                      advice="Differs", values=values)

    def choices(self, status: Status) -> list[Choice]:
        dpi, want = status.values.get("dpi"), status.values.get("desktop")
        out = []
        if want:
            out.append(Choice(f"Match desktop ({_pct(want)}%)", "match", want,
                              primary=want != dpi and not status.values.get("chosen"),
                              tooltip="Follow the desktop's scale, read from the main screen"))
        for pct in self.SIZES:
            size = desktop_dpi(pct / 100)
            out.append(Choice(f"{pct}%", "size", size, checked=size == dpi))
        return out

    def choices_label(self, status: Status) -> str:
        return "Change size"

    def choose(self, ctx: Context, key: str, payload: object) -> list[str]:
        if key not in ("match", "size") or not isinstance(payload, int):
            return super().choose(ctx, key, payload)
        set_interface_size(ctx, payload, chosen=key == "size")
        return [f"Interface size set to {_pct(payload)}%"
                + (", to match the desktop" if key == "match" else "")
                + ". It takes effect the next time Affinity starts."]


def desktop_dpi(scale: float) -> int:
    """LogPixels for a desktop scale (decision 14): 96 x the scale, on Wine's
    12-dpi steps, 96 to 480. No resolution table: a 4K screen at 150% is
    144 (150%), not the old installer's 192."""
    return max(96, min(480, round(96 * scale / 12) * 12))


# Wine reads the first (win32u/font.c); the second mirrors it.
DPI_KEYS = (r"Control Panel\\Desktop", r"Software\\Wine\\Fonts")
# The manager's own notes inside a prefix, so they travel with clones,
# backups and renames. SIZE_MARK: "chosen" or "desktop".
MANAGER_KEY = affinityupdate.MANAGER_KEY
SIZE_MARK = "InterfaceSize"


def set_interface_size(ctx: Context, dpi: int, *, chosen: bool = False) -> None:
    """Write LogPixels with Wine stopped, so the wineserver cannot write the
    old value back over it, and note whether the size was chosen or follows
    the desktop."""
    require_quiet(ctx.prefix)
    reg = ctx.prefix / "user.reg"
    for key in DPI_KEYS:
        regfile.set_values(reg, key, {'"LogPixels"': f'"LogPixels"=dword:{dpi:08x}'})
    how = "chosen" if chosen else "desktop"
    regfile.set_values(reg, MANAGER_KEY, {f'"{SIZE_MARK}"': f'"{SIZE_MARK}"="{how}"'})


def choose(ctx: Context, key: str, choice: str, payload: object) -> list[str]:
    """Carry out a component's own choice (Check.choices) by its key."""
    by_key = {c.key: c for c in components()}
    if key not in by_key:
        raise InstallError(f"There is no component {key!r}.")
    return by_key[key].choose(ctx, choice, payload)


# Where a Wine build from our builder keeps the combined Windows.winmd it
# generates from Wine's own IDL (builder patch 0183), relative to the build.
SHIPPED_WINMD = Path("share") / "wine" / "winmd" / "Windows.winmd"
SHADOWED = ".wine-shadowed"


def shipped_winmd(prefix: Path) -> Path | None:
    """The Windows.winmd the prefix's Wine build ships, if it ships one.
    Builds before it do not: the catalog's pinned download stands in."""
    link = store.wine_link(prefix)
    if link is None:
        return None
    path = link / SHIPPED_WINMD
    return path if path.is_file() else None


def metadata_folders(prefix: Path) -> list[Path]:
    """Every folder in system32 named WinMetadata in any case. Wine looks
    the folder up whatever its case and reads only one of them, whichever
    its directory listing gives first; Python is case-sensitive, so placing
    the file in WinMetadata beside wine.inf's winmetadata made a second
    folder that Wine never read."""
    sys32 = prefix / "drive_c" / "windows" / "system32"
    try:
        return sorted(p for p in sys32.iterdir()
                      if p.name.lower() == "winmetadata" and p.is_dir())
    except OSError:
        return []


def metadata_folder(prefix: Path) -> Path:
    """The folder to use: the one holding Windows.winmd, else the one there
    is (wine.inf makes winmetadata), else a new WinMetadata."""
    folders = metadata_folders(prefix)
    for folder in folders:
        if (folder / "Windows.winmd").is_file():
            return folder
    if folders:
        return folders[0]
    return prefix / "drive_c" / "windows" / "system32" / "WinMetadata"


def merge_metadata_folders(ctx: Context) -> None:
    """Leave one metadata folder: each other one is moved whole into the
    kept folder's .wine-shadowed, where Wine does not look (it reads only
    the .winmd files directly in the folder). Nothing is deleted."""
    keep = metadata_folder(ctx.prefix)
    for folder in metadata_folders(ctx.prefix):
        if folder == keep:
            continue
        aside = keep / SHADOWED
        aside.mkdir(exist_ok=True)
        dest = aside / folder.name
        n = 1
        while dest.exists():
            n += 1
            dest = aside / f"{folder.name}-{n}"
        folder.replace(dest)
        ctx.log(f"Moved the second metadata folder, {folder.name}, into {keep.name}/{SHADOWED}")


def shadowing_winmds(folder: Path) -> list[str]:
    """Wine's own per-namespace files (windows.storage.winmd and the rest,
    lower case, from wine.inf), which RoResolveNamespace finds before the
    combined Windows.winmd. Any .winmd but that one."""
    if not folder.is_dir():
        return []
    return sorted(p.name for p in folder.iterdir()
                  if p.suffix.lower() == ".winmd" and p.name != "Windows.winmd")


def move_shadows_aside(folder: Path) -> int:
    """Move the shadowing files into .wine-shadowed: they are Wine's, and
    wineboot puts them back whenever the prefix is updated."""
    moved = shadowing_winmds(folder)
    if moved:
        (folder / SHADOWED).mkdir(exist_ok=True)
        for name in moved:
            (folder / name).replace(folder / SHADOWED / name)
    return len(moved)


class WinMetadataCheck(Check):
    def status(self, ctx: Context) -> Status:
        folders = metadata_folders(ctx.prefix)
        if len(folders) > 1:
            names = ", ".join(f.name for f in folders)
            return Status(State.BROKEN, f"two metadata folders ({names}); Wine reads only one, "
                          "so documents handed to Affinity may never open")
        winmd = metadata_folder(ctx.prefix) / "Windows.winmd"
        shadows = shadowing_winmds(winmd.parent)
        if not winmd.is_file():
            return Status(State.MISSING, "Windows.winmd is not installed")
        if shadows:
            return Status(State.BROKEN, f"{len(shadows)} per-namespace files shadow Windows.winmd, "
                          "so documents handed to Affinity never open")
        have = _sha(winmd)
        shipped = shipped_winmd(ctx.prefix)
        if shipped is not None:
            if have == _sha(shipped):
                return Status(State.OK, "Windows.winmd, from the Wine build")
            if have == _cat(ctx)["winmetadata"].files["Windows.winmd"]:
                return Status(State.OUTDATED, "Windows.winmd, the third-party copy",
                              available="the one this Wine build ships")
            return Status(State.OUTDATED, "Windows.winmd, not the one this Wine build ships",
                          available="the one this Wine build ships")
        if have != _cat(ctx)["winmetadata"].files["Windows.winmd"]:
            return Status(State.BROKEN, "Windows.winmd is not the pinned file")
        return Status(State.OK, "Windows.winmd")

    def install(self, ctx: Context) -> None:
        """The combined Windows.winmd -- the one the Wine build ships, else
        the catalog's pinned download -- in the one metadata folder, and
        Wine's shadowing files moved aside (into .wine-shadowed, as the
        installer does: they are Wine's, and wineboot puts them back
        whenever the prefix is updated, which is why this check exists)."""
        require_quiet(ctx.prefix)
        shipped = shipped_winmd(ctx.prefix)
        if shipped is not None:
            source, where = shipped, "from the Wine build"
        else:
            source, where = _piece(ctx, "winmetadata") / "Windows.winmd", "downloaded"
        merge_metadata_folders(ctx)
        folder = metadata_folder(ctx.prefix)
        _place(source, folder / "Windows.winmd")
        moved = move_shadows_aside(folder)
        if moved:
            ctx.log(f"Moved {moved} of Wine's per-namespace winmd files aside")
        ctx.log(f"Installed Windows.winmd ({where})")


# The two .NET Framework assemblies winetricks' dotnet48 leaves out: Microsoft's
# offline installer carries them only in its packages for Windows 8 and later,
# which it does not install under Wine. Name -> SHA-256 of the file.
WINRT_FACADES = {
    "System.Runtime.WindowsRuntime": "1e1e6b4ac4e758fe1066e315f7928c393e1216dbe55c318803dd107123e1a8e3",
    "System.Runtime.WindowsRuntime.UI.Xaml": "8e035a8667213e5a87b69757251a00c7c5f72c5b1b8f7578ec20688629b189e1",
}
NDP48 = "ndp48-x86-x64-allos-enu.exe"
NDP48_URL = ("https://download.visualstudio.microsoft.com/download/pr/"
             "7afca223-55d2-470a-8edc-6a1739ae3252/abd170b4b0ec15ad0222a809b761a036/" + NDP48)
NDP48_SHA256 = "95889d6de3f2070c07790ad6cf2000d33d9a1bdfc6a381725ab82ab1c314fd53"
NDP48_SIZE = 72721568
NDP48_WINDOWS10 = "x64-Windows10.0-KB4486153-x64.cab"


def winrt_facade(prefix: Path, name: str) -> Path:
    return (prefix / "drive_c/windows/Microsoft.NET/assembly/GAC_MSIL" / name
            / "v4.0_4.0.0.0__b77a5c561934e089" / f"{name}.dll")


def _ndp48(ctx: Context) -> Path:
    """Microsoft's .NET 4.8 offline installer: the copy dotnet48 left in
    winetricks' cache, or else a download of the same file."""
    from .. import managerfiles
    cached = managerfiles.winetricks_cache() / "dotnet48" / NDP48
    if cached.is_file() and _sha(cached) == NDP48_SHA256:
        return cached
    art = catalog_mod.Artifact(kind="dotnet48", id="4.8", version="4.8", url=NDP48_URL,
                               sha256=NDP48_SHA256, size=NDP48_SIZE)
    fetch = ctx.options.get("fetch")
    progress = download_note(ctx, f"{NDP48} (Microsoft's .NET 4.8 installer)")
    try:
        if callable(fetch):
            return store.download(art, progress, fetch=fetch)
        return store.download(art, progress)
    except store.StoreError as exc:
        raise InstallError(str(exc)) from exc
    finally:
        ctx.note("")


class WinRtFacadesCheck(Check):
    """System.Runtime.WindowsRuntime and its UI.Xaml companion, in the GAC.
    Without the first, .NET cannot compile
    Serif.Affinity.Application.ProcessCommandLineArguments, so a running
    Affinity drops whatever another start hands it. For the Canva sign-in
    that leaves the sign-in window open, the main window black, and the
    sign-in unsaved (measured on 3.3.3 with a trace of the managed calls,
    2026-12-11). The old installer copied the same two files in."""

    def status(self, ctx: Context) -> Status:
        missing = [n for n in WINRT_FACADES if not winrt_facade(ctx.prefix, n).is_file()]
        if missing:
            return Status(State.MISSING, f"{', '.join(missing)} not installed, so a running "
                          "Affinity cannot take the Canva sign-in")
        return Status(State.OK, "System.Runtime.WindowsRuntime")

    def install(self, ctx: Context) -> None:
        require_quiet(ctx.prefix)
        hosttools.require((hosttools.SEVEN_ZIP,), InstallError)
        installer = _ndp48(ctx)
        run = ctx.options.get("run")
        runner = run if callable(run) else subprocess.run
        for stale in ctx.prefix.glob(".winrt-facades-*"):
            shutil.rmtree(stale, ignore_errors=True)
        # In the prefix: /tmp may be RAM, and the Windows 10 package is 350 MB.
        with tempfile.TemporaryDirectory(prefix=".winrt-facades-", dir=ctx.prefix) as tmp:
            ctx.log(f"Taking .NET's WinRT facades out of {NDP48}")
            # 7z exits 1 on warnings: the files it produced decide.
            runner(["7z", "e", "-y", f"-o{tmp}", str(installer), NDP48_WINDOWS10],
                   capture_output=True, check=False)
            package = Path(tmp) / NDP48_WINDOWS10
            if not package.is_file():
                raise InstallError(f"7z could not take {NDP48_WINDOWS10} out of {NDP48}. "
                                   "Check the free disk space.")
            out = Path(tmp) / "facades"
            runner(["7z", "e", "-y", f"-o{out}", str(package),
                    *(f"msil_{n.lower()}_b77a5c561934e089_*/*" for n in WINRT_FACADES)],
                   capture_output=True, check=False)
            for name, want in WINRT_FACADES.items():
                source = out / f"{name.lower()}.dll"
                if _sha(source) != want:
                    raise InstallError(f"{name}.dll was not found in Microsoft's package, or is not "
                                       "the file that was tested, so it was not used.")
                _place(source, winrt_facade(ctx.prefix, name))
        ctx.log("Installed .NET's WinRT facades (System.Runtime.WindowsRuntime)")


class AffinityCheck(Check):
    """Affinity itself, and Update Affinity (decision 16): the release the
    daily check found (the affinity_latest option), Update, Update a copy
    instead, and Undo update. An update available is advice, not a problem,
    and Update all leaves it out: it is a backup, a download of nearly 1 GB and
    Serif's setup window, which wants a click."""

    def status(self, ctx: Context) -> Status:
        if not probe.has_affinity(ctx.prefix):
            return Status(State.MISSING, "Affinity is not installed")
        version = probe.affinity_version(ctx.prefix)
        if not version:
            # Decision 9: there, at a version. A file whose version cannot be
            # read is a damaged or unfinished install.
            return Status(State.BROKEN, "Affinity.exe is there, but its version cannot be read: "
                          "the install is damaged or did not finish")
        found = ctx.options.get("affinity_latest")
        latest = found.get("version") if isinstance(found, dict) else None
        rec = affinityupdate.record(ctx.prefix)
        values = {"version": version, "latest": latest,
                  "undo": (rec.from_version or "the version before")
                  if rec is not None and rec.usable else None}
        detail = f"Affinity {version}" if version else "Affinity (version unknown)"
        cat = _cat(ctx)
        values["latest_untested"] = cat.untested_affinity(latest)
        if affinityupdate.newer(latest, version):
            when = found.get("published") if isinstance(found, dict) else ""
            untested = ", not yet tested with this manager" if values["latest_untested"] else ""
            return Status(State.OK, f"{detail}; {latest} is out" + (f" ({when})" if when else "")
                          + untested, advice="Update", values=values)
        if cat.untested_affinity(version):
            # Installed by Affinity's own updater, or from a file of one's own.
            return Status(State.OK, f"{detail}, not yet tested with this manager: it will "
                          "probably work; if not, please open an issue on the manager's GitHub",
                          advice="Untested", values=values)
        return Status(State.OK, detail, values=values)

    def choices(self, status: Status) -> list[Choice]:
        v = status.values
        out = []
        if affinityupdate.newer(v.get("latest"), v.get("version")):
            tip = ("Back up Affinity and its settings, then run Serif's setup over it, then "
                   "check everything again")
            if v.get("latest_untested"):
                tip += ". " + affinityupdate.untested_note(v["latest"])
            out.append(Choice(f"Update to {v['latest']}", "update", v["latest"], primary=True,
                              tooltip=tip))
            out.append(Choice("Update a copy instead", "update-copy", v["latest"],
                              tooltip="Clone this prefix and update the clone; this one stays "
                                      "as it is"))
        # The old Update and AffinityUpdater.sh could do this; New prefix's
        # Options was the only place left that took a file of one's own (R26).
        if v.get("version"):
            out.append(Choice("Update from an installer file of your own…", "update-file",
                              tooltip="Back up Affinity and its settings, then run the "
                                      "Affinity setup you choose over it, then check "
                                      "everything again"))
        if v.get("undo"):
            out.append(Choice(f"Undo update (back to {v['undo']})", "undo", v["undo"],
                              tooltip="Put back the Affinity and settings backed up before the "
                                      "last update"))
        return out

    def choices_label(self, status: Status) -> str:
        return "Update…"            # an installer file of one's own, or Undo update

    def choose(self, ctx: Context, key: str, payload: object) -> list[str]:
        if key == "update":
            return update_affinity(ctx)
        if key == "update-copy":
            return update_affinity(ctx, backup=False)
        if key == "undo":
            name = str(ctx.options.get("name") or ctx.prefix.name)
            try:
                return affinityupdate.undo(name, ctx.prefix)
            except (affinityupdate.backups.BackupError, OSError) as exc:
                raise InstallError(str(exc)) from exc
        return super().choose(ctx, key, payload)

    def install(self, ctx: Context) -> None:
        require_quiet(ctx.prefix)
        affinity_setup.install(ctx)
        version = probe.affinity_version(ctx.prefix)
        if version and _cat(ctx).untested_affinity(version):
            ctx.log(affinityupdate.untested_note(version))


def _percent_note(ctx: Context, what: str) -> Callable[[int], None]:
    """A progress callback that notes the percentage only when it changes:
    the copy reports many times a percent (R92: 1,381 notes for one
    backup)."""
    last: list[int] = []

    def note(pct: int) -> None:
        if not last or last[0] != pct:
            last[:] = [pct]
            ctx.note(f"{what}: {pct}%")
    return note


def update_affinity(ctx: Context, *, backup: bool = True) -> list[str]:
    """Update Affinity in place (decision 16): the automatic Program-level
    backup (unless this prefix is itself the copy being updated), Serif's
    setup over Affinity, then whatever the checks find the update undid. The
    backup is recorded for Undo update; the one from the update before is
    deleted."""
    require_quiet(ctx.prefix)
    name = str(ctx.options.get("name") or ctx.prefix.name)
    before = probe.affinity_version(ctx.prefix)
    found = ctx.options.get("affinity_latest")
    target = (found.get("version") if isinstance(found, dict) else None) or "the current release"
    own = ctx.options.get("affinity_installer")
    if isinstance(own, (str, Path)):
        # The version in the file names the backup (R92); a file it cannot
        # be read from is named instead, and the setup says what it is.
        try:
            target = release.of_file(own).version
        except release.Unknown:
            target = f"the setup in {Path(own).name}"
    elif _cat(ctx).untested_affinity(target) and not ctx.ask(
            f"Affinity {target} is not tested yet",
            affinityupdate.untested_note(target) + "\n\nThe update backs up Affinity first, so "
            "Undo update can put this version back.\n\nUpdate anyway?"):
        return [f"Affinity was not updated: {target} is not tested yet."]
    made = None
    if backup:
        ctx.log("Backing up Affinity and its settings before the update (Program level)")
        location = ctx.options.get("backup_location")
        try:
            made = affinityupdate.back_up(
                name, ctx.prefix, target,
                location=Path(location) if isinstance(location, (str, Path)) else None,
                progress=_percent_note(ctx, "Backing up before the update"))
        except (affinityupdate.backups.BackupError, OSError) as exc:
            raise InstallError(f"The backup before the update could not be made, so Affinity "
                               f"was not updated: {exc}") from exc
        finally:
            ctx.note("")
        ctx.log(f"Backed up to {made.path}")
    old, new = affinity_setup.update(ctx)
    if new == old:
        if made is not None:
            try:
                affinityupdate.backups.remove(made)
            except (affinityupdate.backups.BackupError, OSError):
                pass
        raise InstallError(f"Affinity is still {old or before}: the setup ended without "
                           "updating it.")
    out = [f"Affinity updated from {old} to {new}."]
    if new and _cat(ctx).untested_affinity(new):
        out.append(affinityupdate.untested_note(new))
    affinityupdate.seen(ctx.prefix, new)        # the manager's own change: no "it changed" note
    # Recorded now, as soon as the version changed: after the repairs below,
    # a failed step (or Affinity started as the setup closed) left Undo
    # offering the version before last, and this backup recorded nowhere
    # (R79).
    if made is not None:
        try:
            require_quiet(ctx.prefix)
            out += affinityupdate.replace_record(ctx.prefix, made, old or "", new or "")
            out.append(f"Undo update puts {old} back, from {made.path.name}.")
        except InstallError:
            ctx.log(f"Affinity is running, so the update's backup could not be recorded "
                    f"for Undo; it is at {made.path}")
            out.append(f"The backup of {old} is at {made.path}; Undo update could not be "
                       "recorded while Affinity runs. Restore it from Backups if needed.")
    redone = fix(ctx, None, include_updates=False)
    if redone:
        out.append("Set up again after the update: "
                   + ", ".join(c.title for c, _before, _after in redone))
    return out


WEBVIEW2_APPDEFAULTS = webview2.APPDEFAULTS


class WebView2Check(Check):
    """The runtime that draws Affinity's Help, and msedgewebview2.exe run as
    Windows 7: as Windows 11 its browser process crashes, Help stays empty
    and Affinity dies on the next opening (runtimes 142 and 159).

    First choice (decision 7, A4): Microsoft's Fixed Version runtime, unpacked
    once into the store and named by the prefix's WebView2 policy; no setup
    program, no Edge Update. Fallback: the Evergreen runtime's own setup, as
    before. A prefix that already has the Evergreen runtime keeps it."""

    def _evergreen(self, ctx: Context) -> list[str]:
        app = ctx.prefix / "drive_c" / "Program Files (x86)" / "Microsoft" / "EdgeWebView" / "Application"
        return sorted(p.parent.name for p in app.glob("*/msedgewebview2.exe")) if app.is_dir() else []

    def _win7(self, ctx: Context) -> bool:
        version = _string(_reg(ctx.prefix, "user.reg", WEBVIEW2_APPDEFAULTS).get("Version"))
        return (version or "").lower() == "win7"

    def _fixed(self, ctx: Context) -> Status | None:
        """The Fixed Version runtime's state when the policy names one, else
        None. It wins over an Evergreen runtime, as in WebView2 itself."""
        named = webview2.policy(ctx.prefix)
        if named is None:
            return None
        folder = webview2.unix_path(ctx.prefix, named)
        if not webview2.has_runtime(folder):
            return Status(State.BROKEN, f"WebView2's folder {named} is missing, so Affinity's Help is blank")
        version = webview2.store_version(folder, store.root(_base(ctx)))
        pinned = _cat(ctx).pieces.get(webview2.STORE_KIND)
        if version is not None and pinned is not None and version != pinned.id:
            return Status(State.OUTDATED, f"WebView2 {version}; {pinned.id} is on offer",
                          available=pinned.id)
        return Status(State.OK, f"WebView2 {version or named} (Fixed Version, shared)")

    def status(self, ctx: Context) -> Status:
        fixed = self._fixed(ctx)
        if fixed is not None and fixed.state is State.BROKEN:
            return fixed
        found = self._evergreen(ctx)
        if fixed is None and not found:
            return Status(State.MISSING, "WebView2 is not installed, so Affinity's Help is blank")
        if not self._win7(ctx):
            what = fixed.detail if fixed is not None else f"WebView2 {found[-1]}"
            return Status(State.BROKEN, f"{what} is not set to run as Windows 7, "
                          "so Help may stay blank")
        if fixed is not None:
            return fixed
        return Status(State.OK, f"WebView2 {found[-1]}")

    def _use_fixed(self, ctx: Context) -> None:
        """The pinned Fixed Version runtime, unpacked in the store, named by
        the prefix's policy. Raises InstallError when it cannot be used."""
        if webview2.STORE_KIND not in _cat(ctx).pieces:
            raise InstallError("the catalog names no Fixed Version runtime")
        folder = _piece(ctx, webview2.STORE_KIND)
        named = webview2.windows_path(ctx.prefix, folder)
        if named is None:
            raise InstallError(f"no drive letter in this prefix reaches {folder}")
        webview2.set_policy(ctx.prefix, named)
        ctx.log(f"WebView2 {_cat(ctx)[webview2.STORE_KIND].version} (Microsoft's Fixed Version "
                f"runtime) is used from the shared store: {named}")

    def _use_evergreen(self, ctx: Context) -> None:
        setup = _piece(ctx, "webview2") / _cat(ctx)["webview2"].file_name
        ctx.log("Running the WebView2 Runtime setup (a few minutes)")
        # The setup returns once the runtime is in; Edge Update, which it
        # leaves running for ever, is ended by the stop that follows.
        winerun.wine_program(ctx, str(setup), "/silent", "/install", allow_failure=True)
        if not self._evergreen(ctx):
            raise InstallError("The WebView2 setup finished without installing the runtime; "
                               f"see {winerun.LOG_NAME} in the prefix folder.")

    def install(self, ctx: Context) -> None:
        require_quiet(ctx.prefix)
        fixed = self._fixed(ctx)
        needed = (fixed.state is not State.OK) if fixed is not None else not self._evergreen(ctx)
        if needed:
            try:
                self._use_fixed(ctx)
            except InstallError as exc:
                # A policy naming a folder that is not there would keep Help
                # blank even with the Evergreen runtime installed.
                if fixed is not None and fixed.state is State.BROKEN:
                    webview2.clear_policy(ctx.prefix)
                if fixed is not None and fixed.state is State.OUTDATED:
                    ctx.log(f"The newer Fixed Version WebView2 could not be set up ({exc}); "
                            "the one in use stays")
                else:
                    ctx.log(f"Microsoft's Fixed Version WebView2 could not be set up ({exc}); "
                            "installing the Evergreen runtime instead")
                    if not self._evergreen(ctx):
                        self._use_evergreen(ctx)
        regfile.set_values(ctx.prefix / "user.reg", WEBVIEW2_APPDEFAULTS,
                           {'"Version"': '"Version"="win7"'})
        ctx.log("WebView2 set to run as Windows 7")
        # In system.reg the services are under ControlSet001: CurrentControlSet
        # is only a link there (regedit follows it; a file edit cannot).
        services = r"System\\ControlSet001\\Services"
        for name in ("edgeupdate", "edgeupdatem"):
            key = f"{services}\\\\{name}"
            if regfile.read_values(ctx.prefix / "system.reg", key) and regfile.set_values(
                    ctx.prefix / "system.reg", key, {'"Start"': '"Start"=dword:00000004'}):
                ctx.log(f"Edge Update's {name} service set not to start")


def _overrides(prefix: Path) -> dict[str, str]:
    return {k.lower(): (_string(v) or "") for k, v in
            _reg(prefix, "user.reg", r"Software\\Wine\\DllOverrides").items()}


class Vkd3dCheck(Check):
    def status(self, ctx: Context) -> Status:
        art = _cat(ctx)["vkd3d-proton"]
        app = probe.affinity_dir(ctx.prefix)
        names = {rel.rsplit("/", 1)[-1]: sha for rel, sha in art.files.items()}
        present = {n: _sha(app / n) for n in names}
        if not any(present.values()):
            return Status(State.MISSING, "vkd3d-proton is not beside Affinity.exe")
        wrong = [n for n, sha in names.items() if present[n] != sha]
        if wrong:
            return Status(State.BROKEN, f"{', '.join(wrong)} beside Affinity.exe "
                          f"{'is' if len(wrong) == 1 else 'are'} not vkd3d-proton {art.version}")
        ov = _overrides(ctx.prefix)
        if not all(ov.get(d, "").startswith("native") for d in ("d3d12", "d3d12core")):
            return Status(State.BROKEN, "the d3d12 overrides are missing, so Wine's own D3D12 is used")
        return Status(State.OK, f"vkd3d-proton {art.version}")

    def install(self, ctx: Context) -> None:
        """The two DLLs beside Affinity.exe -- where Affinity's own load
        finds them first -- and native-first overrides so Wine uses them."""
        require_quiet(ctx.prefix)
        if not probe.has_affinity(ctx.prefix):
            raise InstallError("Affinity is not installed, and vkd3d-proton goes beside it.")
        unpacked = _piece(ctx, "vkd3d-proton")
        app = probe.affinity_dir(ctx.prefix)
        for rel in _cat(ctx)["vkd3d-proton"].files:
            _place(unpacked / rel, app / rel.rsplit("/", 1)[-1])
        changed = regfile.set_values(ctx.prefix / "user.reg", r"Software\\Wine\\DllOverrides",
                                     {'"d3d12"': '"d3d12"="native,builtin"',
                                      '"d3d12core"': '"d3d12core"="native,builtin"'})
        if changed:
            ctx.log("Set the d3d12 overrides to native first")
        ctx.log(f"Installed vkd3d-proton {_cat(ctx)['vkd3d-proton'].version}")


# AffinityPluginLoader's files, which the loader replaces; any left behind
# would load the old one.
APL_FILES = ("AffinityHook.exe", "AffinityBootstrap.dll", "AffinityPluginLoader.dll")
# Its settings, carried to the loader's names: old -> new.
APL_SETTINGS = {"apl.toml": "aol.toml", "winefix.toml": "fixes.toml"}


class LoaderCheck(Check):
    def status(self, ctx: Context) -> Status:
        art = _cat(ctx)["loader"]
        app = probe.affinity_dir(ctx.prefix)
        leftovers = [n for n in APL_FILES if (app / n).exists()]
        present = {rel: _sha(app / rel) for rel in art.files}
        if not any(present.values()):
            if leftovers:
                return Status(State.OUTDATED, "AffinityPluginLoader (the old loader)", available=art.version)
            return Status(State.MISSING, "the Affinity on Linux loader is not installed")
        if leftovers:
            return Status(State.BROKEN, "AffinityPluginLoader's files are still there and would load the old loader")
        if any(present[rel] != sha for rel, sha in art.files.items()):
            have = probe._pe_product_version(app / "aol-loader.dll")
            label = f"loader {have}" if have else "a different loader version"
            return Status(State.OUTDATED, label, available=art.version)
        kept = sorted((app / APL_KEPT_PLUGINS).glob("*.dll"))
        if kept:
            how = ("run through its compatibility layer" if (app / APL_COMPAT).is_file()
                   else "not loaded")
            return Status(State.OK, f"loader {art.version}; {len(kept)} plugin(s) made for "
                          f"AffinityPluginLoader in {APL_KEPT_PLUGINS.as_posix()}, {how}")
        return Status(State.OK, f"loader {art.version}")

    def install(self, ctx: Context) -> None:
        """Every file of the pinned loader into Affinity's folder, then the
        old loader retired (retire_apl: its settings carried to the new
        names, its own files removed, plugins someone added for it kept),
        and an old WineFix d2d1.dll renamed aside."""
        require_quiet(ctx.prefix)
        if not probe.has_affinity(ctx.prefix):
            raise InstallError("Affinity is not installed, and the loader goes beside it.")
        unpacked = _piece(ctx, "loader")
        app = probe.affinity_dir(ctx.prefix)
        count = 0
        for f in sorted(unpacked.rglob("*")):
            if f.is_file() and f.name != store.MARKER:
                _place(f, app / f.relative_to(unpacked))
                count += 1
        ctx.log(f"Installed {count} files of loader {_cat(ctx)['loader'].version}")
        retire_apl(app, ctx.log)
        beside = app / "d2d1.dll"
        if beside.is_file():
            aside = _free_name(beside.with_name("d2d1.dll.winefix-old"))
            beside.replace(aside)
            ctx.log(f"An old WineFix d2d1.dll was shadowing Wine's; renamed to {aside.name}")


APL_KEPT_PLUGINS = Path("aol") / "apl-plugins"
APL_KEPT_CONFIG = Path("aol") / "apl-config"
# From loader 1.1.0: what runs the plugins in APL_KEPT_PLUGINS.
APL_COMPAT = Path("aol") / "compat" / "AffinityPluginLoader.dll"


def _free_name(path: Path) -> Path:
    """path, or path.2, path.3 ... whichever does not exist yet."""
    n, candidate = 2, path
    while candidate.exists() or candidate.is_symlink():
        candidate = path.with_name(f"{path.name}.{n}")
        n += 1
    return candidate


def _is_winefix(path: Path) -> bool:
    return path.name.lower().split(".", 1)[0] == "winefix"


def retire_apl(app: Path, log: Callable[[str], None]) -> None:
    """Retire AffinityPluginLoader without losing anything the user added.

    Its own files go (AffinityHook.exe and the rest, WineFix, which the
    loader's fixes replace, and its logs); its two settings files carry to
    the loader's names. Plugins someone installed for it are moved, never
    deleted, to aol/apl-plugins, and their settings to aol/apl-config. A
    loader with the compatibility layer (APL_COMPAT, from 1.1.0) runs them
    from there; an older one does not look there. Anything else left in
    apl/ keeps the folder, renamed apl.old."""
    apl = app / "apl"
    for old, new in APL_SETTINGS.items():
        src, dest = apl / "config" / old, app / "aol" / "config" / new
        if src.is_file() and not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
            log(f"Kept your settings from {old} as aol/config/{new}")
    removed = [n for n in APL_FILES if (app / n).is_file()]
    for n in removed:
        (app / n).unlink()
    if not apl.is_dir():
        if removed:
            log("Removed AffinityPluginLoader, which this loader replaces: " + ", ".join(removed))
        return
    kept: list[str] = []
    plugins = apl / "plugins"
    if plugins.is_dir():
        for item in sorted(plugins.iterdir()):
            if _is_winefix(item) and item.is_file():
                item.unlink()
                if "WineFix" not in removed:
                    removed.append("WineFix")
                continue
            dest = _free_name(app / APL_KEPT_PLUGINS / item.name)
            dest.parent.mkdir(parents=True, exist_ok=True)
            item.replace(dest)
            kept.append(item.name)
        plugins.rmdir()
    config = apl / "config"
    if config.is_dir():
        for item in sorted(config.iterdir()):
            if item.name in APL_SETTINGS and item.is_file():
                item.unlink()
                continue
            dest = _free_name(app / APL_KEPT_CONFIG / item.name)
            dest.parent.mkdir(parents=True, exist_ok=True)
            item.replace(dest)
        config.rmdir()
    if (apl / "logs").is_dir():
        shutil.rmtree(apl / "logs")
    if any(apl.iterdir()):
        aside = _free_name(app / "apl.old")
        apl.replace(aside)
        log(f"Left files in apl/ that are not AffinityPluginLoader's own; the folder is kept as {aside.name}")
    else:
        apl.rmdir()
    removed.append("apl/")
    log("Removed AffinityPluginLoader, which this loader replaces: " + ", ".join(removed))
    if kept:
        how = ("The loader runs them through its compatibility layer."
               if (app / APL_COMPAT).is_file() else "The Affinity on Linux loader does not load them.")
        log(f"Kept {len(kept)} plugin file(s) made for AffinityPluginLoader in "
            f"{APL_KEPT_PLUGINS.as_posix()}: " + ", ".join(kept) + ". " + how)


TITLE_PLUGIN = Path("aol") / "plugins" / "aol-document-title.dll"
TITLE_SETTING = "document_title_in_menu_bar"
_TITLE_ON = re.compile(rf"^\s*{TITLE_SETTING}\s*=\s*true\b", re.MULTILINE)
_TITLE_OFF = re.compile(rf"^\s*{TITLE_SETTING}\s*=\s*false\b", re.MULTILINE)


def _setting_in(path: Path, pattern: re.Pattern) -> bool:
    try:
        return bool(pattern.search(path.read_text(encoding="utf-8-sig")))
    except (OSError, UnicodeDecodeError):
        return False


def _version_tuple(text: str | None) -> tuple[int, ...]:
    return tuple(int(p) for p in re.findall(r"\d+", text or "")[:3])


class SignInCheck(Check):
    """The Canva sign-in. Affinity asks for a free Canva account before it can
    be used, and the sign-in lives in the prefix (Wine's credential store and
    Affinity's session record: signincopy), so each prefix is signed in on its
    own. The manager cannot sign in for anybody, so until it is done this is a
    warning (advice) rather than a problem, and the row's choices are the ways
    to do it: sign in from Affinity, or carry the sign-in over from another
    prefix that has it. Asked for by Joshua, 2026-12-10, after a sign-in on
    iosephus never came back."""

    def status(self, ctx: Context) -> Status:
        from .. import signincopy

        if not (probe.affinity_dir(ctx.prefix) / "Affinity.exe").is_file():
            return Status(State.OFF, "once Affinity is installed", action=False)
        if signincopy.signed_in(ctx.prefix):
            return Status(State.OK, "signed in")
        return Status(State.OK, "not signed in yet: Affinity asks for a free Canva account"
                      + sign_in_destination(ctx.prefix),
                      advice="Not signed in", values={"sources": signed_in_elsewhere(ctx.prefix)})

    def choices(self, status: Status) -> list[Choice]:
        if not status.advice:
            return []
        out = [Choice("Sign in…", "signin", primary=True,
                      tooltip="How to sign in from Affinity, and start it here if it is not open")]
        out += [Choice(f"Copy the sign-in from {name}", "copy", path,
                       tooltip=f"{name} is signed in: carry its sign-in here. Affinity must be "
                               "closed here.") for name, path in status.values.get("sources", [])]
        out.append(Choice("Sign-in help…", "help",
                          tooltip="When the sign-in does not come back from the browser: "
                                  "paste its link"))
        return out

    def choices_label(self, status: Status) -> str:
        return "Sign in"

    def choose(self, ctx: Context, key: str, payload: object) -> list[str]:
        from .. import signincopy

        if key != "copy" or not isinstance(payload, str):
            return super().choose(ctx, key, payload)
        require_quiet(ctx.prefix)
        source = Path(payload)
        if not signincopy.copy(source, ctx.prefix):
            return [f"{source.name} is not signed in any more; nothing was copied."]
        return [f"Canva sign-in copied from {source.name}."]


def sign_in_destination(prefix: Path) -> str:
    """Where a sign-in started here would come back, when that is not here:
    for the row, so it shows before anybody signs in. Empty when it comes
    back here, or nobody can say."""
    from .. import defaultentry

    try:
        if not defaultentry.sign_in_supported(prefix):
            return ("; this prefix's Wine cannot take the sign-in from the browser: change "
                    "Wine to the recommended build first")
    except OSError:
        return ""
    elsewhere = defaultentry.sign_in_elsewhere()
    if elsewhere:
        return (f"; the browser hands Canva sign-ins to {elsewhere}, not here: Make Default "
                "here first, or use Sign-in help")
    return ""


def signed_in_elsewhere(prefix: Path) -> list[tuple[str, str]]:
    """The other managed prefixes that are signed in to Canva: (name, path)."""
    from .. import registry, signincopy

    here = Path(prefix).expanduser().resolve()
    out = []
    for entry in registry.Registry().entries:
        path = Path(entry["path"]).expanduser()
        try:
            if path.resolve() != here and signincopy.signed_in(path):
                out.append((entry["name"], str(path)))
        except OSError:
            continue
    return out


class DocumentTitleCheck(Check):
    """The Affinity Document Title plugin: optional. Up to loader 1.0.2 the
    fixes plugin showed the title; a prefix where it is still turned on
    there (fixes.toml, which the 1.1.0 fixes rewrite without it at their
    first start) has it as MISSING, so Update all keeps the name in the
    menu bar across the loader update. Anywhere else it is OFF."""

    def status(self, ctx: Context) -> Status:
        art = _cat(ctx).pieces.get("document-title")
        if art is None:
            return Status(State.UNKNOWN, "this version of the manager does not list it", action=False)
        app = probe.affinity_dir(ctx.prefix)
        dll = app / TITLE_PLUGIN
        if not dll.is_file():
            if _setting_in(app / "aol" / "config" / "fixes.toml", _TITLE_ON):
                return Status(State.MISSING, "the loader's fixes showed the title until 1.1.0; "
                              "install this to keep it")
            return Status(State.OFF, "optional: the document's name in the menu bar")
        want = art.files.get(TITLE_PLUGIN.as_posix())
        if want and _sha(dll) != want:
            have = probe._pe_product_version(dll)
            return Status(State.OUTDATED, f"version {have}" if have else "a different version",
                          available=art.version)
        fixes = probe._pe_product_version(app / "aol" / "plugins" / "aol-fixes.dll")
        if fixes and _version_tuple(fixes) < (1, 1):
            return Status(State.OK, f"{art.version}; stays off until the loader is 1.1.0 or later, "
                          "whose fixes leave the title to it")
        if _setting_in(app / "aol" / "config" / "document_title.toml", _TITLE_OFF):
            return Status(State.OK, f"{art.version}, turned off in Affinity's Preferences")
        return Status(State.OK, art.version)

    def install(self, ctx: Context) -> None:
        require_quiet(ctx.prefix)
        if not probe.has_affinity(ctx.prefix):
            raise InstallError("Affinity is not installed, and the plugin goes beside it.")
        if "document-title" not in _cat(ctx).pieces:
            raise InstallError("This version of the manager does not list the Document title plugin.")
        unpacked = _piece(ctx, "document-title")
        app = probe.affinity_dir(ctx.prefix)
        for f in sorted(unpacked.rglob("*")):
            if f.is_file() and f.name != store.MARKER:
                _place(f, app / f.relative_to(unpacked))
        ctx.log(f"Installed Affinity Document Title {_cat(ctx)['document-title'].version}")


LAUNCHER_EXE = "affinity-on-linux.exe"


class LauncherCheck(Check):
    """affinity-on-linux.exe beside Affinity.exe. Since loader 1.2.0 it comes
    in the loader's release (decision 10), so its version is the loader's;
    the check compares the copy with the pinned file's SHA-256, which also
    puts back a copy an Affinity update removed."""

    def status(self, ctx: Context) -> Status:
        art = _cat(ctx)["launcher"]
        exe = probe.affinity_dir(ctx.prefix) / LAUNCHER_EXE
        sha = _sha(exe)
        if sha is None:
            return Status(State.MISSING, "affinity-on-linux.exe is not installed, so documents "
                          "cannot be opened from the file manager")
        if sha != art.files.get(LAUNCHER_EXE, art.sha256):
            have = probe._pe_product_version(exe)
            label = (f"affinity-on-linux.exe {have}" if have and not have.startswith("0.0")
                     else "affinity-on-linux.exe, an earlier build")
            return Status(State.OUTDATED, label, available=art.version)
        from . import winelook
        if winelook.url_command_broken(ctx):
            return Status(State.BROKEN, "Windows' own affinity:// registration names an "
                          "Affinity.exe that is not there, so a sign-in link the router "
                          "misses goes nowhere")
        return Status(State.OK, f"affinity-on-linux.exe ({art.version})")

    def install(self, ctx: Context) -> None:
        from . import winelook
        require_quiet(ctx.prefix)
        if not probe.has_affinity(ctx.prefix):
            raise InstallError("Affinity is not installed, and the launcher goes beside it.")
        exe = probe.affinity_dir(ctx.prefix) / LAUNCHER_EXE
        art = _cat(ctx)["launcher"]
        if _sha(exe) != art.files.get(LAUNCHER_EXE, art.sha256):
            unpacked = _piece(ctx, "launcher")
            _place(unpacked / LAUNCHER_EXE, exe)
            ctx.log(f"Installed affinity-on-linux.exe {art.version}")
        if winelook.repair_url_command(ctx, probe.affinity_dir(ctx.prefix) / "Affinity.exe"):
            ctx.log("Pointed Windows' affinity:// registration at Affinity.exe")


def _gpus(ctx: Context) -> list[gpus.Gpu]:
    given = ctx.options.get("gpus")
    if isinstance(given, list):
        return given
    return gpus.listing()


def last_used_gpu(ctx: Context) -> str:
    """What the newest Start and check of this prefix saw Affinity use
    (decision 13: the GPU actually used), as "last start: Vulkan on the
    Intel driver, through i915"; "" when it was never checked here. The
    folder comes in the startchecks option (the panel passes it)."""
    folder = ctx.options.get("startchecks")
    if not isinstance(folder, (str, Path)):
        return ""
    from .. import startcheck
    found = startcheck.saved(ctx.prefix, Path(folder))
    if not found:
        return ""
    data = found[-1][1]
    by_what = {f.get("what"): f for f in data.get("findings", []) if isinstance(f, dict)}
    parts = []
    vulkan = by_what.get("Vulkan", {}).get("detail", "")
    m = re.search(r"on (?:the )?(.+?)(?: driver)?[.:]", vulkan)
    if m:
        parts.append(f"Vulkan on {m.group(1)}")
    gpu = by_what.get("GPU", {}).get("detail", "")
    m = re.search(r"through (.+)\.$", gpu)
    if m:
        parts.append(f"through {m.group(1)}")
    if not parts:
        return ""
    when = str(data.get("started", "")).replace("T", " ")[:16]
    return f"last start ({when}): " + ", ".join(parts)


class DesktopCheck(Check):
    """The menu and the Default (decision 15): shown, not changed here. Make
    Default and the menu entries have their own buttons."""

    def status(self, ctx: Context) -> Status:
        from .. import defaultentry, desktopentry
        here = ctx.prefix.resolve()

        def runs_here(f: Path) -> bool:
            target = defaultentry.launched_prefix(f)
            return bool(target) and Path(target).expanduser().resolve() == here
        main = defaultentry.main_entry()
        is_default = main.is_file() and runs_here(main)
        try:
            files = sorted(desktopentry.applications_dir().glob("*.desktop"))
        except OSError:
            files = []
        in_menu = [f for f in files if f != main and desktopentry.is_ours(f) and runs_here(f)
                   and defaultentry.URL_HANDLER != f.name]
        parts = ["the Default: the menu's Affinity and double-clicked documents open it"
                 if is_default else "not the Default"]
        parts.append("has its own menu entry" if in_menu else "no menu entry of its own")
        return Status(State.OK, "; ".join(parts), action=False,
                      values={"default": is_default, "menu": bool(in_menu)})


class GpuCheck(Check):
    """The GPU Affinity runs on (decision 13): the system default unless one
    is chosen here. A hybrid laptop running Affinity on its integrated GPU
    gets a suggestion (advice), never a switch."""

    def status(self, ctx: Context) -> Status:
        st = self._status(ctx)
        used = last_used_gpu(ctx)
        if used:
            st = dataclasses.replace(st, detail=f"{st.detail}; {used}")
        return st

    def _status(self, ctx: Context) -> Status:
        found = _gpus(ctx)
        key = gpus.chosen(ctx.prefix, found)
        values = {"gpus": found, "chosen": key}
        if not found:
            return Status(State.UNKNOWN, "the kernel lists no GPU", values=values)
        first = gpus.default(found)
        if key is not None:
            picked = gpus.find(key, found)
            if picked is None:
                return Status(State.OK, f"the GPU chosen here ({key}) is not in this computer "
                              f"now, so Affinity runs on the default, {first.name if first else '?'}",
                              advice="Gone", values=values)
            where = "here" if gpus.chosen_here(ctx.prefix) else "in the old installer"
            return Status(State.OK, f"{picked.name}, chosen {where}", values=values)
        faster = gpus.suggestion(found)
        if faster is not None and first is not None:
            values["suggest"] = faster.key
            return Status(State.OK, f"{first.name}, the system default; {faster.name} is "
                          "probably faster", advice="Faster GPU", values=values)
        more = f" (one of {len(found)})" if len(found) > 1 else ""
        return Status(State.OK, f"{first.name if first else '?'}, the system default{more}",
                      values=values)

    def choices(self, status: Status) -> list[Choice]:
        found: list[gpus.Gpu] = status.values.get("gpus") or []
        key = status.values.get("chosen")
        if len(found) < 2 and key is None:
            return []
        picked = gpus.find(key, found)
        first = gpus.default(found)
        out = []
        suggest = status.values.get("suggest")
        if suggest:
            faster = gpus.find(suggest, found)
            if faster is not None:
                out.append(Choice(f"Use {faster.name}", "gpu", faster.key, primary=True,
                                  tooltip="Run Affinity on this GPU from the next start"))
        if key is not None and picked is None:
            out.append(Choice("Use the system default", "gpu", None, primary=True))
        out.append(Choice(f"System default ({first.name if first else '?'})", "gpu", None,
                          checked=key is None))
        out += [Choice(g.label, "gpu", g.key, checked=picked == g) for g in found]
        return out

    def choices_label(self, status: Status) -> str:
        return "Change GPU"

    def choose(self, ctx: Context, key: str, payload: object) -> list[str]:
        if key != "gpu":
            return super().choose(ctx, key, payload)
        if payload is None:
            gpus.choose(ctx.prefix, None)
            return ["Affinity runs on the system's default GPU from its next start."]
        picked = gpus.find(str(payload), _gpus(ctx))
        if picked is None:
            raise InstallError(f"The GPU {payload} is not in this computer now.")
        gpus.choose(ctx.prefix, picked)
        return [f"Affinity runs on {picked.name} from its next start."]


# The OpenCL row's word when Affinity runs without it: Joshua, 2026-12-11, after
# a green OK sat beside "off: ...". Off is worth a look, not a problem.
OPENCL_OFF = "OFF"


class OpenClCheck(Check):
    VENDORS = Path("/etc/OpenCL/vendors")

    def status(self, ctx: Context) -> Status:
        # Asked of the same function a launch applies (commands.opencl_off),
        # about the build a launch runs: reading the catalog here on its own
        # once showed "on" while every launch passed opencl=d.
        try:
            build, _ = commands.launch_wine(ctx.prefix)
        except FileNotFoundError:
            return Status(State.UNKNOWN, "no Wine build to start Affinity with")
        why = commands.opencl_off(build, _cat(ctx))
        if why:
            return Status(State.OK, why, advice=OPENCL_OFF)
        if self._stale_override(ctx):
            return Status(State.BROKEN, "a setting left in this prefix from an older Wine turns "
                          "OpenCL off; this Wine does not need it")
        vendors = _path_option(ctx, "opencl_vendors") or self.VENDORS
        listed = sorted(vendors.glob("*.icd")) if vendors.is_dir() else []
        dirs = ctx.options.get("opencl_lib_dirs")
        icds = [p.name for p in listed
                if icd_library_present(p, dirs if isinstance(dirs, (list, tuple)) else None)]
        if not icds:
            found = _gpus(ctx)
            gpu = gpus.find(gpus.chosen(ctx.prefix, found), found) or gpus.default(found)
            what = ("no OpenCL driver is installed on this system; " if not listed else
                    f"{', '.join(p.name for p in listed)} name{'s' if len(listed) == 1 else ''} "
                    "an OpenCL driver whose library is not installed; ")
            return Status(State.OK, what + gpus.opencl_advice(gpu), advice=OPENCL_OFF)
        return Status(State.OK, "on (" + ", ".join(icds) + ")")

    # The old installer wrote opencl="" (off) into the prefix on the Wine
    # builds where OpenCL hangs Affinity's start, and a Wine change swaps
    # only the Wine: the setting stayed, and OpenCL stayed off for good on
    # a build that works (queue O3, its disable_opencl_if_needed). The
    # manager turns it off at launch instead, so the registry's is always
    # a leftover when the launch would leave OpenCL on.
    OVERRIDES = r"Software\\Wine\\DllOverrides"

    def _stale_override(self, ctx: Context) -> bool:
        data = _reg(ctx.prefix, "user.reg", self.OVERRIDES).get("opencl")
        return data is not None and _string(data) == ""

    def install(self, ctx: Context) -> None:
        require_quiet(ctx.prefix)
        if regfile.remove_values(ctx.prefix / "user.reg", self.OVERRIDES, ["opencl"]):
            ctx.log("Removed the leftover setting that turned OpenCL off")


LIBRARY_DIRS = ("/usr/lib", "/usr/lib64", "/usr/lib/x86_64-linux-gnu", "/lib", "/lib64",
                "/lib/x86_64-linux-gnu", "/usr/local/lib", "/usr/local/lib64")


def icd_library_present(icd: Path, dirs=None) -> bool:
    """Whether the library an OpenCL .icd file names is there: the file
    alone is left behind when a driver package goes (R30). A full path is
    looked at; a bare name in the usual library folders, then in ld.so's
    cache when the caller did not give the folders."""
    try:
        name = icd.read_text(errors="replace").strip()
    except OSError:
        return False
    if not name:
        return False
    if name.startswith("/"):
        return Path(name).is_file()
    for d in (dirs if dirs is not None else LIBRARY_DIRS):
        if (Path(d) / name).is_file():
            return True
    if dirs is not None:
        return False
    try:
        cache = subprocess.run(["ldconfig", "-p"], capture_output=True, text=True,
                               timeout=5, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return True                     # cannot tell: do not call a driver missing on a guess
    return any(line.strip().startswith(name + " ") for line in cache.splitlines())


WINE_AND_WINDOWS = "Wine and Windows"
AFFINITY = "Affinity"
ADD_ONS = "Affinity on Linux add-ons"
GROUPS = (WINE_AND_WINDOWS, AFFINITY, ADD_ONS)


def components() -> list[Check]:
    """Everything the instant check looks at, in install order, which is the
    order the panel shows it."""
    from . import precompile, winelook
    W, A, X = WINE_AND_WINDOWS, AFFINITY, ADD_ONS
    return [
        WineCheck("wine", "Wine", "The Wine build this prefix runs on.", group=W),
        # Set as soon as Wine has made the prefix, before .NET's and Serif's
        # setup windows open (install_new), so it is shown where it happens.
        DpiCheck("dpi", "Interface size", "How large Affinity draws its interface.", group=W),
        DotNetCheck("dotnet48", ".NET Framework 4.8", "Affinity 3 is a .NET 4.8 application.",
                    requires=("wine",), group=W),
        VcRuntimeCheck("vcrun2022", "Visual C++ runtime",
                       "Microsoft's C++ runtime, for Affinity's native code.", requires=("wine",), group=W),
        FontsCheck("fonts", "Core fonts", "Tahoma, Arial and the other fonts Affinity's interface uses.",
                   requires=("wine",), group=W),
        WindowsVersionCheck("winver", "Windows version", "The Windows version Wine reports to Affinity.",
                            requires=("wine",), group=W),
        RendererCheck("renderer", "Wine renderer", "How Wine draws: Vulkan, or OpenGL.",
                      requires=("wine",), group=W),
        winelook.WineColorsCheck("colors", "Wine's window colors",
                                 "The colors of Wine's own windows: file pickers, message boxes.",
                                 requires=("wine",), group=W),
        winelook.Crypt32Check("crypt32", "crypt32",
                              "Wine's own certificate library, which HTTPS needs.",
                              requires=("wine",), group=W),
        winelook.DisplayDriverCheck("display", "Display driver",
                                    "X11: our window fixes need it.", requires=("wine",), group=W),
        GpuCheck("gpu", "GPU", "The graphics card Affinity runs on.", group=W),
        WinMetadataCheck("winmetadata", "WinRT metadata",
                         "What lets a running Affinity receive documents and the Canva sign-in.",
                         requires=("wine",), group=W),
        WinRtFacadesCheck("winrt-facades", ".NET WinRT facades",
                          "What lets .NET run the code that takes the Canva sign-in; "
                          "winetricks' .NET 4.8 leaves it out.",
                          requires=("wine", "dotnet48"), group=W),
        AffinityCheck("affinity", "Affinity", "Affinity itself.",
                      requires=("wine", "dotnet48", "vcrun2022", "winver"), needs_interaction=True, group=A),
        WebView2Check("webview2", "WebView2", "Draws Affinity's Help window.", requires=("wine", "winver"), group=A,
                      carries_on=True),
        precompile.NativeImagesCheck("native-images", "Native images",
                                     "Affinity's .NET code precompiled, so it warms up faster. "
                                     "Optional.", requires=("affinity", "dotnet48"), group=A),
        SignInCheck("signin", "Canva sign-in",
                    "Affinity asks for a free Canva account; each prefix is signed in once.",
                    requires=("affinity", "winrt-facades"), group=A),
        Vkd3dCheck("vkd3d-proton", "vkd3d-proton", "Affinity's Direct3D 12 drawing, on Vulkan.",
                   requires=("affinity",), group=X),
        LoaderCheck("loader", "Affinity on Linux loader", "Fixes to Affinity's own code, applied as it starts.",
                    requires=("affinity",), group=X),
        DocumentTitleCheck("document-title", "Document title",
                           "Shows the active document's name in the menu bar. Optional.",
                           requires=("loader",), group=X),
        LauncherCheck("launcher", "Launcher", "Opens documents from the file manager and completes the sign-in.",
                      requires=("affinity",), group=X),
        OpenClCheck("opencl", "OpenCL", "GPU compute for some of Affinity's filters.", group=X),
        DesktopCheck("desktop", "Menu and Default",
                     "Whether the menu's Affinity and double-clicked documents open this prefix, "
                     "and whether it has a menu entry of its own.", group=A),
    ]


def fixable(component: Check) -> bool:
    """Whether this component can bring itself right from the manager yet."""
    return type(component).install is not Check.install


StepListener = Callable[[Check, str], None]


def dependents(keys: Collection[str]) -> list[str]:
    """Every component that requires one of keys, directly or through
    another, in install order: what a row's Repair runs after it (decision
    18), when they need it."""
    found = set(keys)
    out = []
    for comp in components():           # install order: a dependent follows what it needs
        if comp.key not in found and any(r in found for r in comp.requires):
            found.add(comp.key)
            out.append(comp.key)
    return out


def fix(ctx: Context, keys: list[str] | None = None, *, include_updates: bool = True,
        include_optional: bool = False, skip: Collection[str] = (),
        on_step: StepListener | None = None, with_dependents: bool = False):
    """Install, repair or update the chosen components (all that can, if
    keys is None), in order, checking each again afterwards. An OUTDATED
    component is updated, with include_updates: the user asked for it.
    An optional one that is not installed (OFF) is installed when named in
    keys, or with include_optional; Update all leaves it out. With
    include_optional, an optional one that fails is logged and skipped.

    skip names components to leave out (the detailed install's WebView2
    switch); on_step(component, "start" | "check" | "done" | "skipped") is
    told around each one ("check": installed, now checked again; "skipped":
    an optional one that failed and was left out). ctx.checkpoint() is
    called before each component, so a pause waits and a cancel stops
    between steps, never inside one.

    Returns [(component, before, after)]. Stops at the first failure with
    InstallError, after anything before it was done."""
    every = components()
    # A row's Repair also sets up again what depends on it, when that now
    # needs it (decision 18): only what is missing or broken, never an
    # optional piece that is off, and never a step that asks the user.
    follow = set(dependents(keys)) if (with_dependents and keys is not None) else set()
    wanted = [c for c in every
              if (keys is None or c.key in keys or c.key in follow) and c.key not in skip]
    by_key = {c.key: c for c in every}
    done = []
    for comp in wanted:
        ctx.checkpoint()
        if keys is None and any(by_key[r].status(ctx).state.needs_install for r in comp.requires):
            continue                    # its prerequisite is not there yet: nothing to build on
        before = comp.status(ctx)
        if comp.key in follow:
            if (comp.needs_interaction or not before.state.needs_install or not before.action
                    or not fixable(comp)):
                continue
            if any(by_key[r].status(ctx).state.needs_install for r in comp.requires):
                continue
        due = (before.state.needs_install or (include_updates and before.state is State.OUTDATED)
               or (before.state is State.OFF and (include_optional or keys is not None)))
        if not due:
            continue
        if not before.action:
            if keys is None:
                continue                    # nothing the manager can do here; the row says what
            raise InstallError(f"{comp.title}: {before.detail}")
        if not fixable(comp):
            if keys is None:
                continue
            raise InstallError(f"{comp.title} is not set up by the manager: its row says what "
                               "to do.")
        if on_step:
            on_step(comp, "start")
        # An optional piece that fails on the way through an install is said
        # in the log and left out; the install carries on. Asked for by
        # name (its own Install button), it fails like anything else.
        optional = before.state is State.OFF and keys is None
        try:
            comp.install(ctx)
        except InstallError as exc:
            if optional:
                ctx.log(f"{comp.title} was not installed: {exc}. It is optional: the install "
                        "carries on without it, and its Install button adds it later.")
            elif comp.carries_on and keys is None:
                ctx.log(f"{comp.title} was not set up: {exc}. Affinity works without it, so the "
                        "install carries on; its row's button tries again.")
            else:
                raise
            if on_step:
                on_step(comp, "skipped")    # not "done": it was not (R56)
            continue
        if on_step:
            on_step(comp, "check")
        after = comp.status(ctx)
        done.append((comp, before, after))
        if on_step:
            on_step(comp, "done")
        if optional and after.state is State.OFF:
            ctx.log(f"{comp.title} still reports that it is not installed. It is optional: the "
                    "install carries on without it.")
            continue
        if (after.state.needs_install or after.state is State.OFF
                or (include_updates and after.state is State.OUTDATED)):
            raise InstallError(f"{comp.title} still reports {after.state.value} after the change"
                               + (f": {after.detail}" if after.detail else ""))
    return done


def install_new(ctx: Context, *, skip: Collection[str] = (),
                on_step: StepListener | None = None):
    """A new prefix, from nothing to Affinity ready to start: every component
    the manager can set up, in order, the optional ones included unless
    skipped. Updates are not part of it (a new prefix gets the current
    pieces anyway). Run again after a failure, it
    carries on where it stopped: each step checks itself first."""
    try:
        ctx.prefix.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise InstallError(f"Could not make the folder {ctx.prefix}: {exc}") from exc
    sized = False

    def size_it() -> None:
        nonlocal sized
        wanted = install_size(ctx.options)
        if wanted is None or not (ctx.prefix / "user.reg").is_file():
            return
        dpi, chosen = wanted
        # Wine's step leaves its wineserver behind for a few seconds, and
        # set_interface_size refuses while anything of Wine runs: measured
        # 2026-12-07, the size was refused there, so .NET's window opened at
        # 96 dpi. Nothing in a new prefix is worth keeping running.
        winerun.stop_unless_affinity(ctx, "the install")
        set_interface_size(ctx, dpi, chosen=chosen)
        sized = True
        ctx.log(f"Interface size set to {_pct(dpi)}%"
                + (", chosen" if chosen else ", to match the desktop's scale"))

    def step(comp, what: str) -> None:
        if on_step:
            on_step(comp, what)
        # As soon as Wine has made the prefix (and its wineserver has gone),
        # so the setup windows that follow -- .NET's, Serif's -- open at the
        # size Affinity will have.
        if what == "done" and comp.key == "wine" and not sized:
            try:
                size_it()
            except InstallError as exc:
                ctx.log(f"Interface size not set yet: {exc}")

    # The install's downloads, one after another in the background while
    # the steps run (prefetch). Only when asked: the window asks; a test or
    # a script that did not gets no network traffic it did not expect.
    queue = prefetch.start(ctx, skip) if ctx.options.get("prefetch") else None
    try:
        done = fix(ctx, None, include_updates=False, include_optional=True, skip=skip,
                   on_step=step)
    finally:
        if queue is not None:
            queue.stop()
    # Rows done early can be undone by later steps: wineboot puts back the
    # per-namespace winmds, a later Wine start dropped font registrations
    # under wine-tkg. The old installer re-ran those repairs at the very
    # end; here every row is looked at once more and anything that now needs
    # it is set up again (R4). Not the ones that ask the user something, and
    # not one already let go on the way (WebView2).
    again = set(skip) | {c.key for c in components() if c.needs_interaction or c.carries_on}
    ctx.log("Checking every part once more")
    done += fix(ctx, None, include_updates=False, skip=again, on_step=step)
    by_key = {c.key: c for c in components()}
    st = by_key["affinity"].status(ctx)
    if st.state is not State.OK:
        raise InstallError(f"Affinity is not installed yet ({st.detail}).")
    if not sized:                   # an install carried on after Wine's step
        size_it()
    return done


def install_size(options: dict) -> tuple[int, bool] | None:
    """(LogPixels, chosen) for a new install: the size picked under Options,
    else the desktop's scale (the window passes its primary screen's), as the
    old installer's one-click setup did; None when neither is known."""
    dpi = options.get("interface_dpi")
    if isinstance(dpi, int) and 96 <= dpi <= 480:
        return dpi, bool(options.get("interface_chosen"))
    scale = options.get("desktop_scale")
    if isinstance(scale, (int, float)) and scale > 0:
        return desktop_dpi(float(scale)), False
    return None


def interface_size(prefix: Path) -> tuple[int, bool]:
    """A prefix's interface size: (LogPixels, whether it was chosen there)."""
    dpi = _dword(_reg(prefix, "user.reg", DPI_KEYS[0]).get("LogPixels")) or 96
    how = _string(_reg(prefix, "user.reg", MANAGER_KEY).get(SIZE_MARK))
    return dpi, how == "chosen"
