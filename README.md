<img src="docs/icon.svg" alt="Affinity on Linux Manager icon" width="96">

# Affinity on Linux Manager

Keep several Affinity installs on one Linux machine, and decide which one your
desktop uses: a working install you cannot afford to break, plus a copy to try
a new Wine build or Affinity release in; backups before an upgrade; a test copy
of a client's setup.

Each install lives in its own Wine *prefix*: a folder holding a complete
Windows environment with Affinity in it. The manager calls them prefixes.

![The manager's window: three prefixes, the Default selected, its state panel all OK](docs/manager-window.png)

## Running it

```sh
curl -fsSL https://github.com/jfacemyer/Affinity-on-Linux-Manager/raw/main/affinity-on-linux-manager.py | python3
```

That downloads the latest release of the manager into
`~/.cache/AffinityOnLinux/` and starts it. Run this way it always starts the
latest release, and works offline from the last copy. It installs nothing on
your system. Deleting the cache folder is always safe.

It needs Python 3.10 or newer and PyQt6. If PyQt6 is missing it offers your
distribution's package first, showing the exact `sudo` command before running
it. Otherwise it downloads PyQt6's official wheels from PyPI into the manager's
own folder, with no password needed, and checks each one against the checksum
pinned in the launcher.

An install also needs `cabextract`, `7z` (7-Zip) and one of `curl`, `wget`
or `aria2c`, plus `zstd` on a Python older than 3.14. Most systems have them.
When one is missing, New prefix says which, with the command for your
distribution, and waits until it is there.

From a clone instead:

```sh
git clone https://github.com/jfacemyer/Affinity-on-Linux-Manager.git
python3 Affinity-on-Linux-Manager/AffinityLinuxManager.py
```

## Help

The manager's **Help** button (or F1) opens the pages in [`help/`](help/):
[Getting started](help/getting-started.md),
[The state panel](help/state-panel.md),
[Troubleshooting](help/troubleshooting.md) and
[Components](help/components.md). Double-click a row of the state panel to
read about that part.

## What it does

### Your installs, at a glance

The main window lists every prefix the manager knows, with what is actually in
it: the Affinity version, the Wine build it runs, its size, whether Affinity is
running in it, which one is the **Default**, which have their own menu entry,
and which are protected against deletion. All of it is read from disk each
time, never remembered, so it cannot go stale.

### A new install

**New prefix** asks for a name (it suggests `AffinityLinux YYYY-MM-DD`, with 02, 03 added only when that is taken) and
installs everything into it itself, one step at a time: the Wine build, the
Windows components, Affinity, vkd3d-proton, the Affinity on Linux loader and
the launcher. Each row of the state panel turns OK as its step finishes. An
install that stops keeps the prefix, and **Retry** carries on from the step that
failed. When it finishes, the new prefix becomes the Default, unless
**Make this new prefix the Default** was unticked.

**Find prefixes** takes over prefixes already on the machine, such as an
installer's `~/.AffinityLinux`, wherever they are, with each one's size and the
day Affinity last ran in it. It can move them into the manager's folder and fix
the launchers that named the old place. **Adopt a folder** in the same window
takes over one the search did not reach.

### The Default

Your application menu's **Affinity** entry and double-clicking an Affinity
document in your file manager can each start only one prefix. That prefix is
the **Default**. **Make Default** moves both to the selected prefix in one
step, and shows what will change first. A new install takes the Default unless
you untick that in New prefix.

The Canva sign-in does not depend on the Default: when the browser hands it
back, it goes to whichever Affinity asked for it, in any prefix the manager
lists, even with the manager closed.

Making a Default also teaches your desktop the Affinity document types and
installs a thumbnailer, so file managers show each document's own preview. In
Dolphin, if you have ever changed its preview settings, turn it on once:
Configure Dolphin > Interface > Previews, tick **Affinity File**, then close
every Dolphin window and open it again. The manager says so when it applies to
you.

**Add to menu** gives any prefix a menu entry of its own, named after it, so you
can start test copies from the menu too. Double-clicked documents still open in
the Default.

### Starting Affinity

**Launch** starts Affinity in the selected prefix. It refuses to start a second
copy in a prefix where Affinity is already running: under Wine, a second start
closes the first, unsaved work included.

**Commands** lists every way to run a prefix: each Wine build in it with each
way of starting Affinity, plus Wine's configuration, registry editor and
winetricks. Copy a command, run it, or add it to your menu.

### Keeping installs safe

**Clone…** is under Prefixes, for the selected prefix. Backups and snapshots
are in **Backup / Snapshot…**, at the top of Maintenance, for the prefix
chosen there.

| | What it is | Use it |
|---|---|---|
| **Back up this prefix…** | An exact copy of the whole prefix, plus the desktop files around it (menu entries, document associations, launchers), kept wherever you choose and never run. | Before an install or an upgrade. **Restore** puts back the prefix, the desktop files, or both. |
| **Clone…** | A second, working prefix in the list. | To try something without touching the original. |
| **Snapshots…** | Just the settings: preferences, workspaces, shortcuts, recent files. A few MB. | Before changing settings. |

The backup dialog shows each location's free space and warns when it is on the
same physical disk as the prefix, which would not survive that disk failing. It
refuses locations that cannot hold a prefix, such as FAT or exFAT drives and
`/tmp`. A restore deletes nothing: whatever it replaces is kept aside, so a
restore can itself be undone. **Backup / Snapshot…** lists every backup, including ones on
a disk that is not plugged in.

A clone keeps the prefix's internal links pointing into the copy, so it can
never write back into the original, and it can leave out Wine builds the
prefix does not use (often 3 GB instead of 11).

**Protect** marks a prefix that must not be deleted.

### Settings from one install to another

**Copy settings…** brings preferences, workspaces, shortcuts, recent files and
drive letters (such as a `W:` your projects live on) into a prefix from another
prefix or a folder. Use it after an install and before Affinity's first start in the
new prefix. A new prefix can also copy them from an existing one as it is
created.

### Repairs and tidying

- **Check fonts** registers the fonts in the prefix's `windows/Fonts` folder
  that are not registered, and removes registrations that point into another
  Wine's folder. Affinity's interface uses the wrong typeface otherwise.
- **Renderer**: a prefix that has lost its renderer setting runs Affinity on
  Wine's OpenGL renderer. The manager puts Vulkan back while nothing runs in it,
  and notes it in the prefix's log. A renderer you chose is kept.
- **Clean** reclaims space: Wine builds the prefix no longer uses, downloads
  already unpacked, Wine's temporary files, and the Affinity installer the old
  installer kept in `Installer/`, each listed with its size. The
  Wine build a prefix runs is never offered. It also offers what every prefix
  shares, marked Shared: Wine builds in the shared store that no prefix links
  to, downloads already unpacked, pieces this manager no longer installs, and
  kept Affinity installers. Wine builds and installers are never ticked for you.
- **Rename / Move…** renames a prefix or moves it to another disk; its menu
  entries, launchers, log and the Default follow.
- **Delete** lists everything the prefix put on the machine, each item with its
  size, before anything is removed, and never touches files it did not create.

### One thing at a time

Only one install, update or repair runs at a time, across all prefixes. Two
at once would fight over the shared store, the download caches and Wine. The
running operation is named at the bottom of the window, with how long it has
taken, and every prefix keeps its own log.

## Where things are kept

```
~/.AffinityLinuxManager/          the base folder (changeable in Settings)
  Manager/
    prefixes.json                 the list of prefixes
    settings.json                 theme, backup location
    logs/                         one log per prefix, each prefix's install log
                                  (<name>.runs.json), and manager-errors.log
    snapshots/                    settings snapshots
    backups.json                  where the backups are
    restores/                     what each restore replaced
    startchecks/                  the last Start and check of each prefix
    sign-in/                      the Canva sign-in router and its log
    host-backups/                 menu entries and file types set aside
  Store/                          Wine builds and pieces every prefix shares
  Backups/                        backups (the default backup location)
  AffinityLinux_2026-10-16/       a prefix
  My_Test_Build/                  another
```

Outside it, in `~/.cache/AffinityOnLinux/`: `downloads/` (what the Store was
unpacked from), `installers/` (kept Affinity installers) and winetricks'
downloads. **Manager Files…** lists all of these. Run from its one-line install,
the manager also keeps the releases it downloaded in
`~/.cache/AffinityOnLinux/manager/` and a copy of its starter in
`~/.local/share/AffinityOnLinux/manager/`; both can be deleted, and the next
start downloads again.

Adopted prefixes can stay where they are; the list records their full path.
`$AFFINITY_MANAGER_HOME` overrides the base folder.

## Requirements

- Python 3.10 or newer, and PyQt6
- For installs: `cabextract`, `7z`, one of `curl`, `wget` or `aria2c`, and
  `zstd` on a Python older than 3.14

## Development

Run the tests with:

```sh
python3 -m pytest tests/ -q
```

## Credits

Affinity on Linux Manager is written by jfacemyer. It grew out of work on the
[Affinity on Linux installer](https://github.com/ryzendew/Linux-Affinity-Installer)
by ryzendew (Mattscreative), which itself began as Twig6943's
[AffinityOnLinux](https://github.com/seapear/AffinityOnLinux) guide and
scripts. Their work showed what an Affinity install on Linux needs; this
project is a separate implementation.

It also relies on:

- the [Affinity Wine builds](https://github.com/jfacemyer/Affinity-on-Linux-Wine-Builder),
  which began on [ElementalWarrior's Wine fork](https://github.com/ElementalWarrior)
  and have since moved beyond it as their base;
- the [Affinity on Linux loader](https://github.com/jfacemyer/AffinityOnLinuxLoader),
  grown from Noah Curoe's AffinityPluginLoader and WineFix;
- [vkd3d-proton](https://github.com/HansKristian-Work/vkd3d-proton) and
  [winetricks](https://github.com/Winetricks/winetricks).

## License

GPL-3.0; see [LICENSE](LICENSE).

Affinity is a commercial product of Serif (Europe) Ltd; you need your own
license to install it. This project is not affiliated with Serif or Canva.
