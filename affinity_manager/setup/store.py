"""The shared store: each pinned download unpacked once, for every prefix.

    <base>/Store/<kind>/<id>/      e.g. Store/wine/11.22-r3/

A Wine build is used by linking a prefix to it (the prefix's Wine link points
into the store), so three prefixes on the same build hold one copy, not three.
That is only safe because a build in the store never changes: it is checked
against the catalog's SHA-256 before it is unpacked, unpacked into a partial
folder and moved into place only when complete, and then made read-only.
Updating Wine is a different folder and a repointed link, never an edit.

The smaller pieces (vkd3d-proton, the loader...) are unpacked here too and
copied from here into each prefix, because they have to sit beside
Affinity.exe; the store is then where a repair copies them from.

Microsoft's Fixed Version WebView2 runtime (webview2-fixed) is used in
place, like Wine: each prefix's WebView2 policy names its folder here, so a
version that a prefix names is never removed (webview2_users).

Nothing is removed while a prefix still links to it. A build no prefix uses
is offered in Clean; it is never deleted behind the user's back.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import tarfile
import threading
import time
import urllib.request
from collections.abc import Callable, Generator, Iterable
from contextlib import contextmanager
from pathlib import Path

from .. import probe, registry
from ..winename import titled
from .catalog import Artifact

MARKER = ".store.json"
# The names a prefix's Wine link has had: the new one first, then the one
# every prefix made by the old installer carries. Both are read, forever.
WINE_LINKS = probe.WINE_LINKS

Progress = Callable[[int, int], None]     # (bytes done, bytes total)


class StoreError(RuntimeError):
    """The message is for the user."""


class InUse(StoreError):
    pass


def root(base: Path | None = None) -> Path:
    return (base or registry.base_dir()) / "Store"


def path_for(art: Artifact, base: Path | None = None) -> Path:
    return root(base) / (art.within or art.kind) / art.id


def cache_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "AffinityOnLinux" / "downloads"


def sha256_of(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(chunk):
            h.update(block)
    return h.hexdigest()


def is_present(art: Artifact, base: Path | None = None) -> bool:
    """Unpacked, complete, and from the download the catalog names."""
    try:
        marker = json.loads((path_for(art, base) / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return marker.get("sha256") == art.sha256


# ── downloading ──────────────────────────────────────────────────────────────
#
# An install downloads its pieces in the background while its steps run
# (prefetch), so a step can reach a file that is still arriving. Each file
# is claimed while it is fetched: a second caller waits for the first,
# shown the first one's progress (and still able to cancel), and then finds
# the file there. Nothing is ever downloaded twice at once.

_claims_lock = threading.Lock()
_claims: dict[str, threading.Lock] = {}
_progress: dict[str, tuple[int, int]] = {}


@contextmanager
def claimed(key: str, progress: Progress | None = None) -> Generator[Progress]:
    """Hold the one claim on a download (key: its target path). Yields the
    progress callback to fetch with, which also tells waiters how far it is."""
    with _claims_lock:
        lock = _claims.setdefault(key, threading.Lock())
    while not lock.acquire(timeout=0.25):
        got = _progress.get(key)
        if progress is not None and got:
            progress(*got)              # may raise Cancelled: nothing held yet

    def report(done: int, total: int) -> None:
        _progress[key] = (done, total)
        if progress is not None:
            progress(done, total)
    try:
        yield report
    finally:
        _progress.pop(key, None)
        lock.release()


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _drop_stale_partials(target: Path) -> None:
    """A download a manager that has gone left half-written."""
    for stale in target.parent.glob(f"{target.name}.partial-*"):
        pid = stale.name.rsplit("-", 1)[-1]
        if pid.isdigit() and int(pid) != os.getpid() and not _pid_alive(int(pid)):
            stale.unlink(missing_ok=True)


def _default_fetch(url: str, dest: Path, progress: Progress | None, total: int) -> None:
    request = urllib.request.Request(url, headers={"User-Agent": "AffinityOnLinuxManager"})
    with urllib.request.urlopen(request, timeout=60) as response, open(dest, "wb") as out:
        done = 0
        while block := response.read(1 << 20):
            out.write(block)
            done += len(block)
            if progress:
                progress(done, total)


def download(art: Artifact, progress: Progress | None = None, fetch=_default_fetch) -> Path:
    """The verified download in the cache, fetching it only if needed. Anything
    that does not match the catalog's SHA-256 is deleted and refused."""
    folder = cache_dir()
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{art.sha256[:16]}-{art.file_name}"
    with claimed(str(target), progress) as report:
        return _download(art, target, report, fetch)


def is_downloaded(art: Artifact) -> bool:
    """In the download cache already (not checked against its hash here)."""
    return (cache_dir() / f"{art.sha256[:16]}-{art.file_name}").is_file()


def _download(art: Artifact, target: Path, progress: Progress, fetch) -> Path:
    if target.is_file() and sha256_of(target) == art.sha256:
        return target
    _drop_stale_partials(target)
    partial = target.with_name(f"{target.name}.partial-{os.getpid()}")
    try:
        # A connection that closes early gives a short file, not an error
        # (http.client returns b""), and it was reported as "not the file
        # that was tested", which reads as tampering, with no retry (R83).
        for attempt in (1, 2):
            fetch(art.url, partial, progress, art.size)
            size = partial.stat().st_size if partial.exists() else 0
            if not art.size or size >= art.size:
                break
            if attempt == 2:
                raise StoreError(
                    f"The download of {art.file_name} was cut short twice ({size:,} of "
                    f"{art.size:,} bytes). Check the connection, then try again.")
        got = sha256_of(partial)
        if got != art.sha256:
            raise StoreError(f"{art.file_name} is not the file that was tested (its SHA-256 "
                             f"is {got[:12]}…, expected {art.sha256[:12]}…), so it was not used.")
        partial.replace(target)
    except OSError as exc:
        raise StoreError(f"Could not download {art.file_name}: {exc}") from exc
    finally:
        partial.unlink(missing_ok=True)
    return target


# ── unpacking ────────────────────────────────────────────────────────────────

def _open_tar(path: Path) -> tarfile.TarFile:
    if path.name.endswith(".tar.zst"):
        try:                                    # Python 3.14+
            return tarfile.open(path, "r:zst")  # type: ignore[call-overload]
        except tarfile.CompressionError:
            pass
        try:
            data = subprocess.run(["zstd", "-dc", str(path)], capture_output=True,
                                  check=True).stdout
        except (OSError, subprocess.CalledProcessError) as exc:
            raise StoreError(f"Unpacking {path.name} needs zstd, which is not installed.") from exc
        return tarfile.open(fileobj=io.BytesIO(data), mode="r:")
    return tarfile.open(path, "r:*")


def _relative(name: str, top: str) -> Path | None:
    """The member's path below the archive's top folder, or None for the top
    folder itself. Raises on anything that would land outside."""
    parts = Path(name).parts
    if not parts or Path(name).is_absolute() or ".." in parts:
        raise StoreError(f"the archive has an unsafe path: {name}")
    if top:
        if parts[0] != top:
            raise StoreError(f"the archive has {name} outside its folder {top}/")
        parts = parts[1:]
    return Path(*parts) if parts else None


def extract(archive: Path, dest: Path, top: str = "") -> None:
    """Unpack into dest, which must not exist yet. Regular files, folders and
    links that stay inside dest only; anything else refuses the archive."""
    dest.mkdir(parents=True)
    real = dest.resolve()
    with _open_tar(archive) as tar:
        for member in tar:
            rel = _relative(member.name, top)
            if rel is None:
                continue
            target = dest / rel
            # A link made earlier in the archive could lead a later entry out
            # of dest: check where this one really lands before writing it.
            if not target.parent.resolve().is_relative_to(real):
                raise StoreError(f"the archive leads outside its folder: {member.name}")
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                target.parent.mkdir(parents=True, exist_ok=True)
                source = tar.extractfile(member)
                assert source is not None
                with source, open(target, "wb") as out:
                    shutil.copyfileobj(source, out)
                target.chmod(0o755 if member.mode & 0o111 else 0o644)
            elif member.issym():
                link = Path(member.linkname)
                if link.is_absolute() or not (target.parent / link).resolve().is_relative_to(real):
                    raise StoreError(f"the archive has a link leading outside it: {member.name}")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.symlink_to(link)
            elif member.islnk():
                source_rel = _relative(member.linkname, top)
                if source_rel is None:
                    raise StoreError(f"the archive has a bad hard link: {member.name}")
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(dest / source_rel, target)
            else:
                raise StoreError(f"the archive has a device or other special file: {member.name}")


def extract_cab(archive: Path, dest: Path, top: str = "") -> None:
    """Unpack a Microsoft cabinet into dest, which must not exist yet, with
    cabextract (a host tool the manager already asks for). cabextract itself
    refuses absolute and ../ names; what it wrote is checked again here, and
    everything must sit in the cabinet's one top folder, which becomes dest."""
    tool = shutil.which("cabextract")
    if tool is None:
        raise StoreError(f"Unpacking {archive.name} needs cabextract, which is not installed.")
    work = dest.with_name(dest.name + ".cab")
    _discard(work)
    work.mkdir(parents=True)
    try:
        # Microsoft's cabinets carry a signature after the data, which
        # cabextract reports as "extra bytes" on stderr and otherwise ignores.
        done = subprocess.run([tool, "-q", "-d", str(work), str(archive)],
                              capture_output=True, text=True, check=False)
        if done.returncode != 0:
            raise StoreError(f"cabextract could not unpack {archive.name}: "
                             f"{(done.stderr or done.stdout).strip()[-300:]}")
        for folder, dirs, files in os.walk(work):
            for name in (*dirs, *files):
                p = Path(folder) / name
                if p.is_symlink() or not (p.is_dir() or p.is_file()):
                    raise StoreError(f"the archive has a link or special file: {p.relative_to(work)}")
        source = work
        if top:
            stray = sorted(p.name for p in work.iterdir() if p.name != top)
            if stray:
                raise StoreError(f"the archive has {stray[0]} outside its folder {top}/")
            source = work / top
            if not source.is_dir():
                raise StoreError(f"the archive has no folder {top}/")
        source.rename(dest)
    finally:
        _discard(work)


def _set_writable(tree: Path, writable: bool) -> None:
    for folder, dirs, files in os.walk(tree, topdown=False):
        for name in files:
            p = Path(folder) / name
            if p.is_symlink():
                continue
            mode = p.stat().st_mode
            p.chmod(mode | stat.S_IWUSR if writable else mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
        d = Path(folder)
        mode = d.stat().st_mode
        d.chmod(mode | stat.S_IWUSR if writable else mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))


def unpack(art: Artifact, progress: Progress | None = None, fetch=_default_fetch,
           base: Path | None = None) -> Path:
    """The artifact unpacked in the store, read-only. Downloads and unpacks it
    if needed; a half-finished earlier attempt is discarded."""
    dest = path_for(art, base)
    if is_present(art, base):
        return dest
    _refuse_replacing_running(art, dest, base)
    archive = download(art, progress, fetch)
    partial = dest.with_name(f"{dest.name}.partial-{os.getpid()}")
    _discard(partial)
    try:
        if art.is_archive:
            extract(archive, partial, art.top)
        elif art.is_cab:
            extract_cab(archive, partial, art.top)
        else:
            partial.mkdir(parents=True)
            shutil.copyfile(archive, partial / art.file_name)
        for rel, want in art.files.items():
            f = partial / rel
            if not f.is_file() or sha256_of(f) != want:
                raise StoreError(f"{art.file_name} unpacked without the expected {rel}.")
        (partial / MARKER).write_text(json.dumps({
            "kind": art.within or art.kind, "id": art.id, "sha256": art.sha256,
            "unpacked": time.strftime("%Y-%m-%dT%H:%M:%S")}) + "\n", encoding="utf-8")
        _set_writable(partial, False)
        if dest.exists() or dest.is_symlink():
            _discard(dest)                     # an incomplete or foreign leftover
        partial.replace(dest)
    except BaseException:
        _discard(partial)
        raise
    return dest


def _refuse_replacing_running(art: Artifact, dest: Path, base: Path | None) -> None:
    """A complete build already here under this id, from another download (a
    test build re-spun under the same id, a catalog whose SHA changed): it
    was deleted and replaced with no check, under any prefix running it
    (R80). Refused while a prefix that links to it has anything running;
    otherwise replaced, as the catalog says this id is now that download."""
    try:
        marker = json.loads((dest / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return                                  # a leftover, not a build
    if marker.get("sha256") == art.sha256 or (art.within or art.kind) != "wine":
        return
    from .. import liveness, registry
    try:
        prefixes = [Path(e["path"]).expanduser() for e in registry.Registry().entries]
    except (OSError, KeyError, TypeError):
        prefixes = []
    busy = [p for p in users(art.id, prefixes, base)
            if liveness.scan(p).state != liveness.QUIET]
    if busy:
        raise StoreError(
            f"{titled(art.id)} in the store is a different build from the one the list now "
            f"names, and it is running in {', '.join(p.name for p in busy)}. Replacing it "
            "would change Wine under that session: close Affinity there, then try again.")


def _discard(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        _set_writable(path, True)
        shutil.rmtree(path)


# ── which prefixes use what ──────────────────────────────────────────────────

def wine_link(prefix: Path) -> Path | None:
    """The prefix's Wine link, under whichever name it has."""
    for name in WINE_LINKS:
        p = Path(prefix) / name
        if p.is_symlink() or p.exists():
            return p
    return None


def linked_build(prefix: Path, base: Path | None = None) -> str | None:
    """The id of the store's Wine build this prefix links to, or None when it
    links elsewhere (its own copy) or has no link."""
    link = wine_link(prefix)
    if link is None:
        return None
    try:
        target = link.resolve(strict=True)
    except OSError:
        return None
    wine_root = (root(base) / "wine").resolve()
    if target.parent == wine_root:
        return target.name
    # A store under another base (a manager run with --base, or a portable
    # copy) is still a shared build, not this prefix's own copy: its marker
    # says so. Offering "Share" for it would download the same Wine again.
    try:
        marker = json.loads((target / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if marker.get("kind") == "wine" and marker.get("id") == target.name:
        return target.name
    return None


def users(build_id: str, prefixes: Iterable[Path], base: Path | None = None) -> list[Path]:
    return [Path(p) for p in prefixes if linked_build(Path(p), base) == build_id]


def unused_wine(prefixes: Iterable[Path], base: Path | None = None) -> list[str]:
    """Wine builds in the store that no given prefix links to."""
    folder = root(base) / "wine"
    if not folder.is_dir():
        return []
    used = {linked_build(Path(p), base) for p in prefixes}
    return sorted(d.name for d in folder.iterdir()
                  if d.is_dir() and ".partial-" not in d.name and d.name not in used)


def remove_wine(build_id: str, prefixes: Iterable[Path], base: Path | None = None) -> None:
    """Delete a Wine build from the store. Refused while any prefix uses it."""
    prefixes = list(prefixes)
    in_use = users(build_id, prefixes, base)
    if in_use:
        raise InUse(f"{titled(build_id)} is still used by " + ", ".join(p.name for p in in_use) + ".")
    target = root(base) / "wine" / build_id
    if target.is_dir():
        _discard(target)
