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

- Make the prefix the Default (**Make Default**).
- Check the **Launcher** and **WinRT metadata** rows; repair either if it
  needs it.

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
`~/.AffinityLinuxManager`). To give up, choose **Remove this prefix…**.
