# Components

Every row of the state panel, in the order it is installed. Each section starts with what the piece is and why Affinity needs it; hover over a row in the state panel to read that part, double-click it for the whole section, or right-click it for links.

## Wine and Windows

### Wine

Wine runs Windows programs on Linux by answering their calls to Windows with Linux code; there is no Windows inside. This build is Wine with the Affinity patch set: fixes for Affinity's drawing, windows, file dialogs, pen tablets and speed that upstream Wine does not have yet.

Project: [Affinity on Linux Wine Builder](https://github.com/jfacemyer/Affinity-on-Linux-Wine-Builder)

The Wine build this prefix runs on. Builds live once in the manager's shared store, and each prefix links to one, so three prefixes on the same build hold one copy. A newer revision of the same Wine is an in-place **Update**.

**Change Wine** lists every build the manager offers, the one in use ticked. A newer revision of the same Wine changes in place. Another Wine version, or an older build, changes **a copy** unless you say otherwise: the manager clones the prefix, then changes the copy, so the prefix you work in stays as it is; once the copy works, Make Default on it. Changing the prefix itself takes a second yes. Either way the prefix is updated for the new Wine (wineboot) and anything the change breaks is set up again. **Undo** in the same menu points the prefix back at the Wine it ran before; that build stays in the store until Clean removes it, and if Clean already has, Undo downloads it again. Affinity has to be closed.

### Interface size

How large Affinity draws its interface, as Windows DPI (96 is 100%). Wine does not follow the desktop's scaling by itself, so on a high-resolution screen Affinity would be drawn tiny without it.

A new install takes the size under **Options** in New prefix: by default the desktop's scale (150% scaling gives 144, which is 150%), read from the main screen, or, when settings are copied from another prefix whose size differs, that prefix's. It is set as soon as Wine has made the prefix, so the setup windows that follow (.NET's, Serif's) open at that size.

When the size differs from the desktop's, the row says **Differs**, which is a suggestion rather than a problem: **Match desktop** sets it to the desktop's in one click. **More**, or **Change size** when it already matches, picks a size by hand from 100% to 300%; a size picked by hand is remembered as chosen, and the row stops suggesting the desktop's. Affinity has to be closed to change it, and the new size shows the next time it starts.

### .NET Framework 4.8

Affinity's interface is written for Microsoft's .NET Framework 4.8 (WPF), the version Windows 10 and 11 ship with, so Affinity cannot start without it. Wine's built-in Mono runs simpler .NET programs, but not Affinity.

Project: [.NET Framework 4.8](https://dotnet.microsoft.com/download/dotnet-framework/net48)

The manager installs Microsoft's own .NET with winetricks. It is the longest step, about five minutes.

### Visual C++ runtime

Microsoft's Visual C++ 2015-2022 runtime: the shared library code (msvcp140, vcruntime140 and others) that programs written in C++ load when they start. Affinity's drawing engine is C++, and Serif ships Microsoft's runtime in Affinity's own folder. Wine has its own versions of these libraries and loads them first unless told otherwise, so the manager sets them to native first.

Project: [Visual C++ Redistributable](https://learn.microsoft.com/cpp/windows/latest-supported-vc-redist)

The row checks those settings (Wine's DLL overrides for msvcp140, vcruntime140, concrt140 and the rest, the same ones winetricks' vcrun2022 writes) and its button writes them. Nothing is installed: Microsoft's runtime installer is no longer run, because Affinity loads the runtime from its own folder, and that installer was the step that sometimes stopped an install. A prefix that already has the runtime installed is left as it is. A program started from another folder, such as a plugin's helper, finds no Microsoft runtime in Windows' system folder and uses Wine's own, as Affinity itself did before these settings; if a plugin fails for that reason, copying the runtime's DLLs from Affinity's folder into the plugin's folder gives it Microsoft's.

MSXML 3 and 6, which earlier installs added, are no longer installed: Affinity does not use them (it reads XML with .NET). Prefixes that have them keep them.

### Core fonts

Tahoma, Arial, Times New Roman and the other Microsoft core fonts. Affinity's interface is drawn in them, and Windows programs find a font by its entry in the registry, so each needs its file and its registration. Without them, bold text in the interface falls back to narrow fonts. Some labels ask for Segoe UI and Segoe UI Symbol, which Wine lacks, so Tahoma and Arial stand in for them.

The manager installs them from Microsoft's original installers, unmodified, checked against the checksums it was tested with: from the project's own download mirror first, then from where winetricks gets them. It needs cabextract for that; without it, or when neither place answers, winetricks installs them instead.

### Windows version

The Windows version Wine tells programs they are running on. Some programs, Affinity's installer among them, change what they do or refuse to run depending on it.

Affinity is tested on Windows 11, and the manager writes Windows 11 into the prefix. Installing .NET leaves the prefix on Windows 7; the manager puts Windows 11 back.

### Wine renderer

Affinity draws with Direct3D, Windows' graphics interface, and Wine turns that into calls to your graphics driver through Vulkan (the default the manager sets) or OpenGL. Affinity's drawing needs one of these two.

**Change renderer** switches between them with Affinity closed; it takes effect at the next start, and the prefix's menu entries are rewritten to match. Try OpenGL only if Affinity draws badly on Vulkan with your driver.

### Wine's window colors

The colors of Wine's own windows: file pickers, message boxes, Serif's setup. Wine's default is light gray, which sits oddly beside Affinity's dark interface, so the manager gives them the dark colors the old installer used.

**Change colors** goes back to Wine's own light colors, and that choice sticks: Update all leaves it alone. Colors you set yourself, with Wine's own settings, are left as they are. A change takes effect at Affinity's next start.

### crypt32

Wine's own certificate library, which every HTTPS connection from the prefix relies on: the Canva sign-in, Affinity's update check, the Help window. `winetricks crypt32` replaces it with Microsoft's, which cannot check certificates under Wine, so all of those fail.

The manager never installs it, but a prefix made elsewhere can have it; the row then says so, and **Repair** sets Wine's own back. **Put Microsoft's crypt32 back** undoes the repair.

### Display driver

Wine draws its windows through its X11 driver, or through its newer Wayland driver. Every window fix in our Wine builds is in the X11 driver, and Wine uses X11 first unless a prefix is set otherwise. A prefix set to Wayland runs without those fixes, so the row says **Wayland** and offers **Switch to X11**; it never switches by itself, since you may have set it on purpose.

### GPU

The graphics card Affinity draws its canvas on and runs its GPU filters on. Most computers have one; on a computer with two, this is where to choose.

It is the system's default (the one driving the screen at boot) unless you choose one with **Change GPU**, which is offered when the computer has more than one. The choice is saved with the prefix by the card's maker, model and slot, not by its place in a list, so it survives adding a card; if the chosen card is gone, the row says **Gone** and Affinity runs on the default. A prefix the old installer made keeps the GPU chosen there until you choose one here. At launch the choice becomes the variables your driver reads: `DRI_PRIME` and `MESA_VK_DEVICE_SELECT` for Mesa drivers (Intel, AMD, nouveau), with `MESA_VK_DEVICE_SELECT_FORCE_DEFAULT_DEVICE` so Affinity sees only the chosen card, PRIME render offload for NVIDIA's own driver. The prefix's menu entries are rewritten to carry them.

After a **Start and check**, the row also says what that start really used: the Vulkan driver Affinity loaded and the kernel driver it held the GPU through.

On a laptop whose screen runs on the integrated GPU while a separate, faster one sits idle, the row says **Faster GPU** and offers it with one click. That is only a suggestion: the manager never switches GPUs by itself.

### WinRT metadata

Windows Runtime metadata (the .winmd files): descriptions of Windows' newer system interfaces, which .NET programs read before they can call them. Affinity uses them to hand a document opened from the file manager to the Affinity already running, and to receive the Canva sign-in from the browser. Wine's own cover only a part, so the manager adds a combined file: the Wine build's own, or a download for older builds.

### .NET WinRT facades

Two small parts of Microsoft's .NET 4.8, System.Runtime.WindowsRuntime and its UI.Xaml companion, which let .NET programs use the WinRT metadata above. Affinity needs them to take the Canva sign-in from the browser: without them, signing in leaves the sign-in window open and the main window black, and Affinity asks again at the next start.

.NET's installer adds them only on Windows 8 and later, so under Wine it leaves them out. The manager takes them out of that same installer, which winetricks keeps after installing .NET. This needs 7z (7-Zip).

## Affinity

### Affinity

Affinity itself: Designer, Photo and Publisher in one app, Affinity 3 by Canva, installed with Serif's own installer, as on Windows.

Installing it opens Serif's own setup window once: click **Install**, then **Close**. If that window crashes before installing anything, the manager can install the package inside it directly, after asking.

Once a day the manager asks Serif's download server which release it is serving (a few small reads, not the whole installer); offline, it says nothing. When a newer Affinity is out, this row says **Update**. That is a suggestion, not a problem, and Update all leaves it out, because an update is a backup, a large download and a click in Serif's setup window.

Each release of the manager names the newest Affinity it was tested with. A newer Affinity still installs and updates, but the manager says it is not yet tested: it will probably work, and if it does not, please open an issue on the [manager's GitHub](https://github.com/jfacemyer/Affinity-on-Linux-Manager/issues). **Update to …** asks before updating to one, and an untested Affinity already installed shows **Untested** on this row.

- **Update to …** first backs up Affinity and its settings (the Affinity + settings level of a backup, a few GB) to your backup location, then opens Serif's setup over the installed Affinity, then checks everything again and sets up whatever the update undid. If the backup cannot be made, nothing is updated.
- **Update a copy instead** clones the prefix and updates the clone; the prefix you work in stays as it is. When it is done, the manager asks whether to make the copy the Default.
- **Update from an installer file of your own…** does the same as **Update to …**, with an Affinity installer you already have: a release you kept, or one you downloaded yourself. It is there even when no newer release is out.
- **Undo update** puts back the Affinity and settings from the backup taken before the last update. The Affinity it replaces is renamed, not deleted. That backup is kept until the next update replaces it, or until you delete it in **Backup / Snapshot…**.

Affinity's own updater works too. The next time the manager checks the prefix it notices the new version, says so above the list, and checks everything again.

### WebView2

Microsoft's WebView2: the Edge browser engine that Windows programs build in to show web pages inside their own windows. Affinity draws its Help window with it. Affinity works without it, but Help stays empty.

The manager uses Microsoft's **Fixed Version** runtime: it is downloaded from Microsoft once, unpacked into the manager's shared store and used from there by every prefix, so nothing is installed inside the prefix and Microsoft's Edge updater never runs. The row then reads "Fixed Version, shared". If it cannot be had, the manager runs Microsoft's usual WebView2 setup in the prefix instead, as it did before. A prefix that already has that runtime keeps it. When a newer manager pins a newer runtime, the row offers **Update**; the older one stays in the store until **Clean** removes it, and is never removed while a prefix uses it.

Either way, the runtime is set to run as Windows 7: as Windows 11 its browser process crashes, Help stays empty, and Affinity can close on the next opening of Help.

Project: [WebView2](https://developer.microsoft.com/microsoft-edge/webview2)

### Native images

Affinity is a .NET program, and .NET compiles a program's code as it runs unless it has native images, made ahead of time. Windows makes them in the background after an install; under Wine nothing does, so the first studio switch in a session took 1.3 to 1.4 seconds instead of 0.8 to 1.0.

A new install makes them with .NET's ngen, which takes a minute or two. They belong to the Affinity they were made from, so after an Affinity update the row offers **Precompile** again. It is optional: if ngen fails, the install carries on, and Affinity runs the same, only slower to warm up.

### Canva sign-in

Affinity asks for a free Canva account before it can be used. You sign in once per prefix: the sign-in is kept inside the prefix, so a clone, a backup or a settings copy carries it, and a new prefix starts signed out. Until it is signed in, this row says **Not signed in** in the warning color; its **Sign in** button explains the steps and starts Affinity if needed, and its menu can copy the sign-in from another prefix that has it.

#### How the sign-in comes back to Affinity

Choosing **Log in** in Affinity opens your browser at Canva. When you are done there, the browser opens an `affinity://` link carrying a one-time code and the id of this sign-in. Affinity takes the link only in the window where you chose Log in, and only while it is still open: an Affinity started afterwards does not know the id and drops the link without a word. So keep that Affinity open until it says you are signed in, and if it was closed, start it and choose Log in again.

The browser hands the link to whatever the desktop runs for `affinity://` links. The manager sets up its own the first time you start Affinity from it or make a prefix the Default, and it does not depend on the Default. It is a small program, the sign-in router, which works with the manager closed. It finds the Affinity that is waiting among the prefixes the manager lists and passes the link to it:

| When the link arrives | What happens |
|---|---|
| Affinity is open in one prefix | The link goes to it. |
| Affinity is open in several prefixes | The link goes to the one that asked for this sign-in, when the Affinity on Linux loader there records which sign-in it waits for; otherwise to the one started last. |
| Affinity is open nowhere | Nothing is started, since a new Affinity could not take the link. A notification says to start Affinity and sign in again. |
| The link is from an earlier attempt | Nothing is passed on. A notification says to choose Log in again and finish in the browser tab that opens. |
| The prefix lacks the [.NET WinRT facades](#net-winrt-facades) | Nothing is passed on, because without them the link leaves the sign-in window open and the main window black. A notification names the row to install. |
| The prefix's Wine cannot take the sign-in | Nothing is passed on, because that Wine would crash Affinity. A notification says so. |
| Affinity is open only in a prefix the manager does not list, and the Affinity on Linux loader there recorded this sign-in | The link goes to it, through that prefix's own launcher and the Wine running it, after the same checks as above. |
| Affinity is open only in a prefix the manager does not list, and nothing there says it asked | Nothing is passed on. For an AppImage, start it from the manager, or once with `--manage make-default`; for any other prefix, add it with **Find prefixes**. Then sign in again. |

Where it lives, for the curious: the router is `~/.AffinityLinuxManager/Manager/sign-in/affinity_sign_in.py`, beside a list of the manager's prefixes (`routes.json`) and a log (`sign-in.log`, which records only the link's length, never the link). The desktop finds it through a hidden menu entry, `~/.local/share/applications/affinity-url-handler.desktop`. The list follows every change to the manager's prefixes. If the router is deleted, the menu entry shows a notification instead of failing silently, and opening the manager once puts the router back; each start of the manager also brings an older router up to date.

An AppImage that leaves another install the Default lists itself with the router on each start (one file in `sign-in/routes.d`), so signing in from the AppImage comes back to it. Its question about becoming the Default says whether that is so.

Before you sign in, the row says where the sign-in would come back when it is not here: to another program that holds `affinity://` links, or nowhere, when this prefix's Wine cannot take it.

When another installer had set up its own handler, the manager asks after an install whether to take it over, and **Make Default** takes it too. The other one is moved into `host-backups` in the manager's directory, not deleted.

If the sign-in never comes back, use **Sign-in help…** in the row's menu: it takes the link from the browser by hand.

### Menu and Default

Says whether this prefix is the Default, the one the menu's **Affinity** entry and double-clicked documents open, and whether it has a menu entry of its own. Nothing here is a problem, and the row has no button: **Make Default** and the menu entries are in the prefix's own menu in the list.

## Affinity on Linux add-ons

### vkd3d-proton

vkd3d-proton translates Direct3D 12, the Windows graphics interface Affinity draws its canvas with, into Vulkan, so the canvas is drawn on your GPU. It is the translation Valve's Proton uses for Windows games.

Project: [vkd3d-proton](https://github.com/HansKristian-Work/vkd3d-proton)

Its files sit next to Affinity.exe; Repair puts them back, for example after an Affinity update.

### Affinity on Linux loader

The Affinity on Linux loader applies fixes to Affinity's own code as it starts: it patches a few of Affinity's .NET methods in memory, for things that behave differently under Wine and that Wine cannot fix from outside. Nothing in Affinity's files is changed. It continues Noah Curoe's AffinityPluginLoader and WineFix, and it runs plugins too.

Project: [Affinity on Linux loader](https://github.com/jfacemyer/AffinityOnLinuxLoader)

Plugins made for AffinityPluginLoader, the loader it replaced, are kept in `aol/apl-plugins` when it is replaced; from version 1.1.0 the loader runs them there, through its compatibility layer.

### Document title

The Affinity Document Title plugin, run by the loader. Affinity names its window only "Affinity", so the active document's name shows only on its tab; this shows it in the menu bar as well, between the menus and the window buttons.

It is optional: a new prefix gets it unless you leave it out under Options, and the panel's Install button adds it later. If it cannot be downloaded during an install, the install carries on without it. Turn it off in Affinity's Preferences. Up to version 1.0.2 the loader's own fixes showed the title, so on a prefix where they did, the manager installs it with the loader update to keep it.

Project: [Affinity Document Title](https://github.com/jfacemyer/AffinityDocumentTitle)

### Launcher

The program the menu entry runs, affinity-on-linux.exe. It starts Affinity with the loader, opens documents from the file manager in the running Affinity, and completes the Canva sign-in. It comes in the loader's release, so the two always have the same version; the row puts it back when an Affinity update removes it.

The row also checks Windows' own registration of affinity:// links inside the prefix, the path a sign-in takes when nothing on the desktop catches it first. Early versions of Affinity 3 registered it one folder short of where Affinity is; **Repair** points it at Affinity.exe.

Project: [Affinity on Linux loader](https://github.com/jfacemyer/AffinityOnLinuxLoader)

### OpenCL

OpenCL lets programs run calculations on the GPU. Affinity uses it to speed up live filters and adjustments; without it they run on the CPU, more slowly.

On some drivers it deadlocks Affinity, so the Wine build's entry in the manager's list says whether it is turned off at launch. The row shows on or off and why; when it is off because no OpenCL driver is installed, it names the driver for the GPU Affinity runs on (Intel's compute runtime, ROCm or Mesa's rusticl for AMD, NVIDIA's own). A prefix the old installer set up on an older Wine can carry a setting that keeps OpenCL off on any Wine; the row then says so, and **Repair** removes it.

## AppImage

### AppImage

An Affinity AppImage is one file that installs Affinity and runs it, carrying its own Wine and fixes. This row is shown only for a prefix made by one, or installed from one with **Install from AppImage…**.

Project: [Affinity on Linux AppImage](https://github.com/jfacemyer/Affinity-on-Linux-AppImage)

It says which AppImage the install came from, whether it runs from the AppImage file or is self-contained, and whether the install from before the last upgrade is kept to go back to.

**Manage** downloads the newest AppImage, from where the AppImage in use says its updates are published, into the folder it is in (the one you have is kept; the download is checked against its published SHA-256), and then offers the upgrade. It also upgrades the install from a newer AppImage you already have, keeping the current one to go back to; goes back to the kept install, which swaps the two so the newer one is kept in its place; deletes the kept install to free its space; and points the manager at the AppImage file again after it was moved. **Not found** means the AppImage an install runs from has moved: use **Locate the AppImage…**. **Interrupted** means an upgrade stopped part way: **Finish or undo** completes it, or puts the install back as it was. The install's settings snapshots are under **Snapshots…** in **Backup / Snapshot…**.

An install that **runs from its AppImage** gets Wine and the fixes from the AppImage, and the AppImage's next upgrade replaces them, so its other rows are shown but not changed: no row buttons, no Update all, and the Wine row reads **In the AppImage**. **Manage as a regular prefix…** hands it to the manager: the recommended Wine is linked in, the install becomes self-contained and no longer needs the AppImage, its menu entries are rewritten, and from then on the manager updates and repairs it like any other prefix. Settings, sign-in and the kept install are not touched, and upgrading it from an AppImage later still works, copying that AppImage's Wine in. When the AppImage it runs from is lost, **Manage** offers four ways out: locate it, download the newest AppImage, upgrade from another AppImage, or manage it as a regular prefix.
