# Troubleshooting

Start with **Start and check…** in the state panel: it says what Affinity
really uses, and most problems below show up there.

## Affinity closes when I start it a second time

Affinity cannot run twice under Wine: the second start takes the first one
down. Use the window that is already open. To open a document in it,
double-click the document; that hands it to the running Affinity once the
prefix is the Default.

## Drawing is slow, or the canvas lags

Run Start and check:

- **vkd3d-proton: Problem**. Affinity is not using vkd3d-proton's Direct3D
  12. Use **Repair** on the vkd3d-proton row.
- **Vulkan: Problem, lavapipe**. Vulkan is running in software, so your
  distribution's Vulkan driver for the GPU is missing. Install it (Mesa's
  Vulkan driver for Intel or AMD, or NVIDIA's driver), then check again.
- **Wine renderer** not set: use **Install** on that row. A renderer you
  chose (OpenGL) is kept.

## The Help window is empty

WebView2 draws it. Use **Install** or **Repair** on the WebView2 row.

## Interface text looks narrow, or a box shows instead of a character

The core fonts are missing or not registered. Use **Install** or **Repair**
on the Core fonts row, or **Check fonts**.

## The interface is too small or too large

The Interface size row in the state panel shows the current size. A new
install sets it from the desktop's scale, read from the main screen when you
press Install. To change it, close Affinity, then use **Match desktop** on
that row, or **More** (or **Change size**) to pick a size. It takes effect
the next time Affinity starts.

## Double-clicked documents do not open, or the Canva sign-in does not come back

- Documents open in the Default: make the prefix the Default (**Make
  Default**).
- The sign-in comes back only to the Affinity where you chose Log in, and
  only while it is open. If it was closed, start it and choose Log in
  again. A notification says why when a link cannot be passed on. How
  it works, step by step: [Canva sign-in](components.md#canva-sign-in).
- When another installer had set up its own handler, the manager asks after
  an install whether to take it over; **Make Default** takes it too. What
  the handler did is in `sign-in/sign-in.log` in the manager's directory.
- Check the **Launcher**, **WinRT metadata** and **.NET WinRT facades**
  rows; repair any that needs it.
- For the sign-in, **Sign-in help…** under Selected prefix is the manual
  way round: with Affinity open in that prefix, copy the address of the
  browser's last page (or the affinity:// link it offers to open), paste it
  there, and press **Hand to Affinity**. The link works for a few minutes
  only; if nothing happens, sign in again and paste the new one.

## The main window is black after signing in

The sign-in window stays open, the main window is black behind Welcome,
and the next start asks you to sign in again. The prefix lacks .NET's WinRT
facades, which the code that takes the sign-in needs. Close Affinity,
install the **.NET WinRT facades** row in the state panel, then start
Affinity and sign in again.

## Affinity hangs at start, or some filters freeze it

OpenCL on some GPU drivers can deadlock Affinity. The OpenCL row shows
whether it is on and which driver; Start and check shows the driver
actually loaded.

## A button says "Close it first"

Something is still running in the prefix. See
[When it refuses](state-panel.md#when-it-refuses).

## The install stopped

The prefix is kept. **Retry** carries on where it stopped; the steps
already done are not done again. What happened is in the prefix's log,
`Manager/logs/<prefix name>.log` in the base folder (normally
`~/.AffinityLinuxManager`), and step by step in **Install log…** in the state
panel. To give up, choose **Remove this prefix…**.
**Report this…** opens an issue about it with the prefix's logs to attach;
see [Reporting a problem](#reporting-a-problem).

## An install step seems stuck

Some Windows setups hang now and then under Wine and never finish. The
manager watches each step: the CPU its programs use, the files they write,
and what Wine prints. A step can be quiet for minutes while it works (.NET
is), so only a step that does none of those things for 5 minutes is taken
to be stuck. Halfway there, the window says what it is waiting on. At 5
minutes the manager stops that step's programs, writes what each was
waiting on into the prefix's `aolm-wine.log`, and runs the step again. A
hung setup usually goes through the second time.

To wait longer before a step counts as stuck, start the manager with
`AFFINITY_STALL_TIMEOUT` set to the seconds to allow, for example
`AFFINITY_STALL_TIMEOUT=900`.

## The manager itself went wrong

An error inside the manager does not close it: it is written to
`Manager/logs/manager-errors.log` in the base folder, with the manager's
version, and the manager carries on. Attach that file when you report it.

## Reporting a problem

**Report a problem** at the top of the window opens a new issue for the
project you choose, in your browser, with your system filled in. If a
prefix is selected, its logs can go with it: the manager gathers them into
one text file in your Downloads folder and shows it selected in the file
manager. Drag the file into the issue's text box, describe what happened,
and press **Create**.

The file holds the manager's log of the prefix, its last install's steps,
and the end of Wine's output, Affinity's `Log.txt` and the loader's log.
Your home folder, user name, computer name, email addresses and anything
like a sign-in code are taken out before it is written, and nothing is
sent until you send it. **Read the report** shows you the file first.

## Colored tool icons (Return Colors)

Affinity 3 draws its tool icons in gray. Return Affinity Colors, by Shawn Beachy, puts version 2's colored icons back by changing Affinity's `Serif.Affinity.dll`. The manager does not do this itself, because it changes Affinity's own files, but an optional helper script runs it for you:

1. Close Affinity in the prefix.
2. Download [return-colors.py](https://github.com/jfacemyer/Affinity-on-Linux-Manager/raw/main/docs/return-colors.py).
3. In a terminal, run `python3 return-colors.py` with the prefix's folder (the Path column in the list), for example `python3 return-colors.py ~/.AffinityLinuxManager/MyPrefix`. Without a folder it lists the prefixes that have Affinity.

It downloads Return Affinity Colors 3.0.1 once (93 MB, checked against its pinned SHA-256), runs it inside the prefix with the prefix's own Wine, and keeps the original DLL in a folder beside the prefix, named like it with `-return-colors-backup` added. Tools that are new in Affinity 3 have no colored icon and stay gray.

- `--restore` puts Affinity's gray icons back; `--status` says which icons the prefix has.
- An Affinity update brings the gray icons back. Run the helper again afterwards.
- If you rename the prefix, rename its backup folder too; delete the folder when you delete the prefix.

## Where did a button from the old installer go?

| Old installer | Here |
|---|---|
| One-Click Full Setup | **New prefix…**. If it stops, **Update all** carries it on. |
| Setup Wine Environment, Install Winetricks Dependencies | Part of New prefix. Each piece is a row in the state panel, with its own Install or Repair. |
| Install System Dependencies | Not a button: a step that needs a system tool says which one is missing. |
| Download Affinity Installer, Affinity (Unified) | Part of New prefix, and the Affinity row's **Install**. Installers are kept, so the next prefix need not download again. |
| Affinity Photo, Designer, Publisher (version 2) | Not here: the manager is for Affinity 3. The old installer still handles version 2. |
| Update Affinity Applications | The Affinity row: **Update to …**, or **Update a copy instead**. |
| Launch Affinity v3 | **Launch**. |
| Switch Wine Version, Update Wine Version | The Wine row: **Change Wine**, or **Update** for a newer revision. |
| Set Windows 11 + Renderer | The Windows version row puts Windows 11 back by itself; the renderer row has **Change renderer**. |
| GPU Selection, GPU rendering | The GPU row: **Change GPU**. |
| Set DPI Scaling | The Interface size row: **Match desktop** or **Change size**. |
| Reinstall WinMetadata | The WinRT metadata row: **Repair**. |
| File Manager Integration, Fix Canva Sign-in (v3) | **Make Default**, and the Launcher, WinRT metadata and .NET WinRT facades rows. |
| Paste Sign-in URL (v3) | **Sign-in help…**, under Selected prefix. |
| WebView2 Runtime (v3) | The WebView2 row: **Install**. |
| Fix Settings (v3), Install Affinity on Linux fixes | The loader row, under Affinity on Linux add-ons: the settings fix is part of the loader. |
| Wine Configuration, Winetricks | **Commands**. |
| Uninstall | **Delete**, under Maintenance. |
| Return Colors (v3) | Not a button: [Colored tool icons](#colored-tool-icons-return-colors) has an optional helper. |
| Install from File Manager, Launch (Ubuntu Snapshot) | Not offered. |
