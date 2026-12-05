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
and lets you change it: the Wine build, an older Affinity from an installer
you kept, whether to set up the Help window and the document's name in the
menu bar, and whose settings to start with. Settings are copied from the
Default prefix, or with no Default from the prefix you used Affinity in
last; choose **Start with Affinity's stock settings** for a clean start.
You can leave them all alone.

## Every day

- **Launch** starts Affinity in the selected prefix.
- **Make Default** decides which prefix the menu's Affinity entry, a
  double-clicked document and the Canva sign-in use.
- The **state panel** under the list shows what is in the selected prefix
  and what needs doing. See [The state panel](state-panel.md).

## Before trying something new

- **Clone…** makes a second prefix to try a new Wine build or Affinity
  release in, so the one you work in stays as it is.
- **Back up this prefix…** keeps a copy you never launch, to restore if
  something goes wrong. **Backups…**, under it, restores one.

Something not right? See [Troubleshooting](troubleshooting.md). What each
part of a prefix is: [Components](components.md).
