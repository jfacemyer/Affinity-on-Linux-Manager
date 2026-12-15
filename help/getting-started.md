# Getting started

The manager keeps your Affinity installs. Each one lives in its own Wine
*prefix*: a folder holding a complete Windows environment with Affinity in
it.

## Install Affinity

1. Press **New prefix**.
2. Keep the suggested name or type your own, then press **Install**.
3. Wait about ten minutes; most of it is .NET. The state panel shows each
   step turning OK.
4. Affinity's own setup window opens once. Click **Install** in it, then
   **Close** when it says it is done.
5. When it finishes, press **Start and check** to start Affinity and see
   that it uses your GPU.

Under **Options** the New prefix window shows what the install will do,
and lets you change it: the Wine build, the Affinity to install (the current
release, an older one from an installer you kept, or **An installer file of
your own…**), whether to set up the Help window and the document's name in
the menu bar, whether the new prefix becomes the Default, whose settings to
start with, and the interface size. Settings are copied from the Default
prefix, or with no Default from the prefix you used Affinity in last; choose
**Start with Affinity's stock settings** for a clean start. You can leave
them all alone.

While it installs, **Pause** stops after the step that is running and waits
there; **Resume** carries on. **Cancel** stops the install and keeps the
prefix. A paused or stopped install, even one the manager was closed in the
middle of, is carried on later with **Resume install** in the state panel,
with the choices it was started with; the steps already done are not done
again. **Install log…** shows every install and update run on the prefix:
what each step did and how long it took.

## Every day

- **Launch** starts Affinity in the selected prefix.
- **Make Default** decides which prefix the menu's Affinity entry, the
  Affinity icon on your Desktop (when you have a Desktop folder) and a
  double-clicked document use. Delete the Desktop icon and it stays deleted. A new prefix becomes the Default when its
  install finishes, unless you uncheck that under Options. The Canva sign-in
  does not depend on it: it comes back to whichever Affinity asked for it,
  even with the manager closed.
- **Stop managing** takes a prefix off the list and leaves its folder alone;
  **Find prefixes** brings it back. **Delete** is the one that removes files.
- The **state panel** under the list shows what is in the selected prefix
  and what needs doing. See [The state panel](state-panel.md).
- **Commands** lists every way the prefix can be run, and Wine's own tools:
  Wine configuration, the registry editor, winetricks (the manager's pinned
  copy, on the prefix's Wine). The manager does not track what those tools
  change; when one that can change the prefix closes, the state panel checks
  it again. Winetricks' window needs zenity or kdialog; without either, it
  opens a terminal set up for the prefix instead.

## Before trying something new

- **Clone…**, under Prefixes, makes a second prefix from the selected one
  to try a new Wine build or Affinity release in, so the one you work in
  stays as it is.
- **Backup / Snapshot…**, at the top of Maintenance, keeps copies
  you never launch. Choose a prefix in it, then **Back up this prefix…**
  for a copy to restore if something goes wrong, or **Snapshots…** for
  just the settings. Its list restores a backup.

## Disk space

- **Clean**, under Maintenance, removes what the selected prefix no longer
  needs: Wine builds it does not use, archives, saved-aside copies, and the
  Affinity installer the old installer kept in the prefix.
- **Manager Files…**, under Maintenance, shows everything the manager keeps
  outside the prefixes: the shared Wine builds and pieces, downloads, kept
  Affinity installers, winetricks' cache and what the earlier installer left.
  Each says what it is for or who uses it. Tick what to remove (**Tick the
  spare ones** picks downloads already unpacked and leftovers); anything in
  use cannot be ticked, and hovering over it says why. Everything there can
  be downloaded again, and nothing is removed while an install is running.

Something not right? See [Troubleshooting](troubleshooting.md). What each
part of a prefix is: [Components](components.md).
