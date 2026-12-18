"""The install's background downloads: one at a time, never twice, and a
step reaching a piece still arriving waits for it with its progress shown.

No network: downloads are served by fake fetches."""
import hashlib
import threading
import time
from pathlib import Path

import pytest

from affinity_manager.setup import affinity_setup, catalog, prefetch, store
from affinity_manager.setup.engine import Cancelled, Context


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def plain(kind, data, name):
    return catalog.Artifact(kind=kind, id="1", version="1", url=f"https://e.org/{name}",
                            sha256=sha(data), size=len(data))


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    return tmp_path


def test_a_second_download_of_the_same_file_waits_for_the_first_and_fetches_nothing(cache):
    data = b"x" * 4096
    art = plain("vkd3d-proton", data, "v.tar.xz")
    release = threading.Event()
    calls, seen = [], []

    def slow_fetch(url, dest, progress, total):
        calls.append(url)
        progress(1024, total)                  # what the waiter is shown
        release.wait(5)
        Path(dest).write_bytes(data)

    first = threading.Thread(target=store.download, args=(art, None), kwargs={"fetch": slow_fetch})
    first.start()
    while not calls:
        time.sleep(0.01)
    threading.Timer(0.6, release.set).start()
    got = store.download(art, lambda done, total: seen.append((done, total)), fetch=slow_fetch)
    first.join(5)
    assert calls == [art.url] and got.read_bytes() == data
    assert (1024, len(data)) in seen               # the waiting step saw the first one's progress


def test_a_waiting_step_can_still_be_cancelled(cache):
    data = b"y" * 100
    art = plain("webview2", data, "w.exe")
    release = threading.Event()
    started = threading.Event()

    def slow_fetch(url, dest, progress, total):
        started.set()
        progress(10, total)
        release.wait(5)
        Path(dest).write_bytes(data)

    first = threading.Thread(target=store.download, args=(art, None), kwargs={"fetch": slow_fetch})
    first.start()
    started.wait(5)

    def cancelled(done, total):
        raise Cancelled("cancelled")
    with pytest.raises(Cancelled):
        store.download(art, cancelled, fetch=slow_fetch)
    release.set()
    first.join(5)


def test_the_queue_fetches_in_the_install_order_and_skips_what_is_there(cache, monkeypatch):
    pieces = {k: plain(k, k.encode() * 50, f"{k}.bin") for k in
              ("winetricks", "winmetadata", "webview2", "webview2-fixed", "vkd3d-proton",
               "loader", "document-title", "launcher")}
    wine = catalog.WineBuild(kind="wine", id="11.22-r4", version="11.22", revision=4,
                             url="https://e.org/wine.tar.xz", sha256=sha(b"wine" * 50),
                             size=200, top="", files={}, recommended=True)
    cat = catalog.Catalog(wine=(wine,), pieces=pieces)
    served = {a.url: k.encode() * 50 for k, a in pieces.items()} | {wine.url: b"wine" * 50}
    order = []

    def fetch(url, dest, progress, total):
        order.append(url.rsplit("/", 1)[-1])
        progress(total, total)
        Path(dest).write_bytes(served[url])
    store.download(pieces["loader"], fetch=fetch)                # already downloaded
    order.clear()
    monkeypatch.setattr(affinity_setup, "prefetch_installer", lambda ctx, progress: order.append("Affinity"))
    ctx = Context(prefix=cache / "p", options={"catalog": cat, "base": cache / "base", "fetch": fetch},
                  log=lambda line: None)
    q = prefetch.start(ctx, skip={"document-title"})
    q.thread.join(10)
    # WebView2's download is the Fixed Version runtime; the Evergreen setup,
    # its fallback, is fetched by the step only when it is needed.
    assert order == ["wine.tar.xz", "winetricks.bin", "winmetadata.bin", "Affinity",
                     "webview2-fixed.bin", "vkd3d-proton.bin", "launcher.bin"]


def test_leaving_webview2_out_leaves_its_download_out(cache, monkeypatch):
    pieces = {k: plain(k, k.encode() * 50, f"{k}.bin") for k in ("webview2", "webview2-fixed", "loader")}
    wine = catalog.WineBuild(kind="wine", id="11.22-r4", version="11.22", revision=4,
                             url="https://e.org/wine.tar.xz", sha256=sha(b"wine" * 50),
                             size=200, top="", files={}, recommended=True)
    cat = catalog.Catalog(wine=(wine,), pieces=pieces)
    monkeypatch.setattr(prefetch.probe, "has_affinity", lambda prefix: True)
    ctx = Context(prefix=cache / "p", options={"catalog": cat, "base": cache / "base"},
                  log=lambda line: None)
    names = [name for name, _job in prefetch.jobs(ctx, skip={"webview2", "wine"})]
    assert names == ["loader.bin (1)"]


def test_no_winmd_download_when_the_wine_build_ships_one(cache, monkeypatch):
    """A build whose catalog entry pins its generated Windows.winmd brings it
    along: the third-party download is left out of the queue."""
    pieces = {k: plain(k, k.encode() * 50, f"{k}.bin") for k in ("winetricks", "winmetadata")}
    wine = catalog.WineBuild(kind="wine", id="12.0-rc1-r7", version="12.0-rc1", revision=7,
                             url="https://e.org/wine.tar.xz", sha256=sha(b"wine" * 50), size=200,
                             top="", files={"share/wine/winmd/Windows.winmd": "b" * 64},
                             recommended=True)
    cat = catalog.Catalog(wine=(wine,), pieces=pieces)
    monkeypatch.setattr(affinity_setup, "prefetch_installer", lambda ctx, progress: None)
    ctx = Context(prefix=cache / "p", options={"catalog": cat, "base": cache / "base"},
                  log=lambda line: None)
    assert [name for name, _ in prefetch.jobs(ctx)] == ["AoL-Manager-Wine-12.0-rc1-r7", "winetricks.bin (1)",
                                                        "Affinity's installer"]


def test_cancelling_the_install_stops_the_queue(cache):
    art = plain("webview2", b"z" * 10, "w.exe")
    stop = []
    q = prefetch.Queue(Context(prefix=cache, cancelled=lambda: bool(stop), log=lambda line: None),
                       [("one", lambda progress: (stop.append(1), progress(1, 2))),
                        ("two", lambda progress: store.download(art, progress))])
    q.start()
    q.thread.join(5)
    assert q.fetched == [] and not store.is_downloaded(art)


def test_the_installer_downloaded_in_the_background_is_the_one_the_step_uses(cache, monkeypatch):
    monkeypatch.setattr(affinity_setup, "kept_current", lambda *a, **k: None)
    fetched = []

    def download(url, dest, progress=None):
        fetched.append(url)
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        Path(dest).write_bytes(b"MZ installer")
        return Path(dest)
    monkeypatch.setattr(affinity_setup, "download", download)
    ctx = Context(prefix=cache / "p", log=lambda line: None)
    assert affinity_setup.prefetch_installer(ctx, None) is True
    path, downloaded = affinity_setup.choose_installer(ctx)
    assert fetched == [affinity_setup.DOWNLOAD_URL] and downloaded and path.read_bytes() == b"MZ installer"
    # Taken once: a later install downloads the current release again.
    affinity_setup.choose_installer(ctx)
    assert len(fetched) == 2


def test_an_install_that_names_its_own_installer_prefetches_none(cache, monkeypatch):
    monkeypatch.setattr(affinity_setup, "download", lambda *a, **k: pytest.fail("downloaded"))
    ctx = Context(prefix=cache, options={"affinity_installer": str(cache / "mine.exe")})
    assert affinity_setup.prefetch_installer(ctx, None) is False


def test_the_queue_says_what_it_fetches_and_how_far_it_has_got(cache):
    lines = []
    q = prefetch.Queue(Context(prefix=cache, log=lambda line: None, background=lines.append),
                       [("AoL-Manager-Wine-12.0-rc1-r5", lambda progress: [progress(n << 20, 200 << 20)
                                                               for n in (0, 1, 2, 2, 200)]),
                        ("Affinity's installer", lambda progress: progress(30 << 20, 0))])
    q.start()
    q.thread.join(5)
    # Once a whole percent: 1 MB of 200 is still 0 %, and is not sent again.
    assert lines == [
        "Downloading in the background: AoL-Manager-Wine-12.0-rc1-r5 (1 more after it)",
        "Downloading in the background: AoL-Manager-Wine-12.0-rc1-r5, 0 of 200 MB (1 more after it)",
        "Downloading in the background: AoL-Manager-Wine-12.0-rc1-r5, 2 of 200 MB (1 more after it)",
        "Downloading in the background: AoL-Manager-Wine-12.0-rc1-r5, 200 of 200 MB (1 more after it)",
        "Downloading in the background: Affinity's installer",
        "Downloading in the background: Affinity's installer, 30 MB so far",
        "",
    ]


def test_a_prefetch_after_the_step_took_the_installer_downloads_nothing(cache, monkeypatch):
    # R85: the step claimed .current-download.exe first; the prefetch, which
    # checked only _prefetched, downloaded 650 MB again under the setup.
    monkeypatch.setattr(affinity_setup, "kept_current", lambda *a, **k: None)
    fetched = []

    def download(url, dest, report=None):
        fetched.append(url)
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        Path(dest).write_bytes(b"MZ installer")
        return Path(dest)
    monkeypatch.setattr(affinity_setup, "download", download)
    ctx = Context(prefix=cache / "p", log=lambda line: None)
    path, _ = affinity_setup.choose_installer(ctx)
    with affinity_setup._using(path):
        assert affinity_setup.prefetch_installer(ctx, None) is False
    assert len(fetched) == 1 and not affinity_setup.in_use(path)
