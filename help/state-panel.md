# The state panel

Select a prefix and the panel under the list shows every part of it, in
three groups: Wine and Windows, Affinity, and the Affinity on Linux add-ons.
Reading it changes nothing.

## What each state means

| State | Means | Button |
|---|---|---|
| ● OK | There and working. | none |
| ▲ Update | There, and something newer or better is available. | **Update** (or **Share**) |
| ○ Missing | Not there yet. | **Install** |
| ✕ Needs repair | There, but not working; the line says why. | **Repair** |
| ? Unknown | The manager could not tell. | none |

A grayed-out button means the manager cannot set that part up yet; the tooltip
says so.

**Share** appears on Wine when the prefix holds its own copy of a Wine build
the manager also keeps in its shared store. Sharing points the prefix at the
shared copy and frees about 800 MB; nothing about how Wine runs changes. The
old copy stays in the prefix until **Clean** removes it. A shared build that no
prefix links to any more is offered in every prefix's **Clean**, marked Shared.

## The buttons at the top

- **Check now** reads the prefix again.
- **Start and check…** starts Affinity, waits until it is up, and reports
  what it really uses: vkd3d-proton, the Vulkan driver, the GPU, OpenCL and
  the loader. Anything it cannot see is reported as unknown, never as fine.
  It leaves Affinity open, and the result is saved with the date; the
  panel's summary line shows the last one. It refuses while any Affinity is
  running, because a second Affinity can take the first one down.
- **Update all** does every Update, Install and Repair the manager can, in
  order.

## When it refuses

Changes need the prefix to be quiet. If Affinity is open there, close it.
If Wine processes are left over after Affinity has closed (an Edge updater,
for example), use **Commands**, then **Shut the prefix down**. That ends
everything in the prefix, so save your work in Affinity first.

Double-click a row to read more about that part in [Components](components.md).
