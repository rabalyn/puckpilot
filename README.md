# Puckpilot

Uses a 3Dconnexion SpaceMouse in Linux apps that do not support it. Made for KDE Plasma on
Wayland. Needs `spacenavd` (running), `python-evdev`, `python-dbus`, `python-gobject` and write
access to `/dev/uinput`.

## Start

    python3 puckpilot.py calibrate   # once: teaches it the six directions
    python3 puckpilot.py             # try it; Ctrl+C stops
    ./install.sh                     # start it with every login
    ./install.sh remove              # undo that; settings stay

## Controls

| Cap | Ordinary apps | Google Maps / Earth | Street View |
|---|---|---|---|
| Slide | scroll | move the map | forward / back: walk |
| Push down / pull up | zoom in / out | zoom in / out | zoom in / out |
| Twist | rotate | rotate | look left / right |
| Tilt | scroll | forward / back: tilt | look up / down |

First button: on / off. Second button: switch between map and Street View controls.

- Keep the pointer over the middle of the map: it is what does the dragging.
- Click once into Street View before walking, so it receives the arrow keys.
- Google Maps only rotates and tilts in its 3D views (Layers > More > Satellite and Globe view).

## Straight up and down in Google Maps

Maps zooms along the line of sight, so in a tilted view it also moves you sideways. The browser
script `puckpilot-maps.user.js` makes pull and push change only the height. Add it to a userscript
manager (Violentmonkey in Zen, Tampermonkey in Chromium) and reload Maps. It works on Google Maps
pages only, sends nothing anywhere, and leaves the ordinary mouse wheel alone (Ctrl + wheel also
goes straight up and down). Without it, or with `zoom_with = "wheel"`, Maps zooms as usual.
Google Earth does not accept this.

## Settings

`~/.config/puckpilot/config.toml` once installed, otherwise `config.toml` here. Changes apply when
you save. A "-" in front of a function reverses it. Windows that match no rule are left alone.

Puckpilot reads the active window's name and title to pick the controls; it does not store or
send them. `python3 puckpilot.py monitor` shows what the cap reports.

## Tests

    python3 -m unittest tests/test_puckpilot.py   # logic
    python3 tests/libinput_check.py               # what the desktop makes of the virtual devices

## Credits

Inspired by [Space Glider](https://apps.metaebene.me/en/space-glider) by Tim Pritlove (Metaebene),
which makes a SpaceMouse scroll, zoom and rotate like a trackpad on macOS. If you use a Mac, get
that one. Puckpilot is an independent project for Linux, written from scratch after the public
description of Space Glider; it shares no code with it and is not affiliated with Metaebene.

## Licence

Copyright (C) 2026 raba. Free software under the GNU General Public License, version 3 or (at your
option) any later version. See [LICENSE](LICENSE).
