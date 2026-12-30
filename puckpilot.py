#!/usr/bin/env python3
# Copyright (C) 2026 raba
# SPDX-License-Identifier: GPL-3.0-or-later
"""Puckpilot: use a 3Dconnexion SpaceMouse in apps that do not support it.

Reads the cap through spacenavd and produces ordinary input through /dev/uinput:
smooth scrolling and trackpad pinches ("glide"), or drags, wheel and arrow keys
("map" and "street"). It only acts in windows that match a rule in the settings.

Inspired by Space Glider for macOS by Tim Pritlove (Metaebene):
https://apps.metaebene.me/en/space-glider
"""
import argparse
import glob
import math
import os
import re
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time
import tomllib

HERE = os.path.dirname(os.path.realpath(__file__))
CONFIG_DIR = os.path.join(
    os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "puckpilot")
SOCKETS = ("/run/spnav.sock", "/var/run/spnav.sock")
FULL = 350.0          # largest value an axis reports
TICK = 1 / 100
BUS = "local.puckpilot"

# spacenavd's axis order: x right, y up, z away from you, then rotations about them.
# Each movement is (axis index, sign); positive means the direction in the comment.
MOVES = {
    "slide_x": (0, 1),    # right
    "slide_y": (2, 1),    # away from you
    "lift": (1, 1),       # up
    "tilt_x": (5, 1),     # to the right
    "tilt_y": (3, -1),    # away from you
    "twist": (4, -1),     # clockwise
}

# Functions that belong to one gesture can run together; gestures take turns.
GESTURE = {
    "scroll_x": "scroll", "scroll_y": "scroll",
    "zoom": "zoom", "rotate": "zoom",
    "pan_x": "pan", "pan_y": "pan",
    "orbit_x": "orbit", "orbit_y": "orbit",
    "look_x": "look", "look_y": "look",
    "walk": "walk",
}


def shape(value, deadzone, curve):
    """Map a raw axis value to -1..1 with a dead zone and a soft start."""
    v = max(-1.0, min(1.0, value / FULL))
    size = abs(v)
    if size <= deadzone:
        return 0.0
    return math.copysign(((size - deadzone) / (1 - deadzone)) ** curve, v)


class Settings:
    def __init__(self, path, calibration=None):
        with open(path, "rb") as f:
            raw = tomllib.load(f)
        self.moves = dict(MOVES)
        if calibration and os.path.exists(calibration):
            with open(calibration, "rb") as f:
                for name, (axis, sign) in tomllib.load(f)["moves"].items():
                    if name not in MOVES or axis not in range(6) or sign not in (-1, 1):
                        raise ValueError(f"bad calibration for {name!r}")
                    self.moves[name] = (axis, sign)
        self.buttons = raw.get("buttons", {})
        self.profiles = {}
        for name, profile in raw.get("profiles", {}).items():
            merged = {**raw.get("defaults", {}), **profile}
            for move, function in merged.get("moves", {}).items():
                if move not in MOVES:
                    raise ValueError(f"profile {name}: unknown movement {move!r}")
                if function.lstrip("-") not in GESTURE and function != "none":
                    raise ValueError(f"profile {name}: unknown function {function!r}")
            if merged.get("zoom_with", "pinch") not in ("pinch", "wheel", "lift"):
                raise ValueError(f"profile {name}: zoom_with must be pinch, wheel or lift")
            if not 0 <= merged.get("deadzone", 0.08) < 1:
                raise ValueError(f"profile {name}: deadzone must be from 0 to below 1")
            self.profiles[name] = merged
        self.rules = []
        for rule in raw.get("windows", []):
            if rule["profile"] not in (*self.profiles, "off"):
                raise ValueError(f"window rule uses unknown profile {rule['profile']!r}")
            self.rules.append((re.compile(rule.get("app", ""), re.I),
                               re.compile(rule.get("title", ""), re.I), rule["profile"]))

    def profile_for(self, app, title):
        for app_re, title_re, profile in self.rules:
            if app_re.search(app) and title_re.search(title):
                return profile
        return "off"


class Dragger:
    """Endless drag: re-grips when the stroke is used up and puts the pointer back."""

    CLICK_SLOP = 8  # a shorter drag could count as a click

    def __init__(self, out):
        self.out = out
        self.reset()

    def reset(self):
        self.down = False
        self.mods = ()
        self.x = self.y = 0            # pointer offset from where it started
        self.fx = self.fy = 0.0        # sub-pixel remainder
        self.path = 0
        self.phase = "drag"

    def move(self, dx, dy, mods, reach):
        self.fx += dx
        self.fy += dy
        if self.phase == "return":     # released on the last tick: go to the far side
            size = math.hypot(self.x, self.y) or 1
            tx, ty = round(-self.x / size * reach * .8), round(-self.y / size * reach * .8)
            self.out.pointer(tx - self.x, ty - self.y)
            self.x, self.y = tx, ty
            self.phase = "drag"
            return
        ix, iy = int(self.fx), int(self.fy)
        if not self.down:
            if abs(ix) + abs(iy) < 2:
                return
            self.mods = tuple(mods)
            for key in self.mods:
                self.out.key(key, True)
            self.out.button(True)
            self.down, self.path = True, 0
            return
        if ix or iy:
            self.fx -= ix
            self.fy -= iy
            self.out.pointer(ix, iy)
            self.x += ix
            self.y += iy
            self.path += abs(ix) + abs(iy)
        if math.hypot(self.x, self.y) >= reach and self.path > self.CLICK_SLOP:
            self._release()
            self.phase = "return"

    def _release(self):
        if self.down:
            if self.path <= self.CLICK_SLOP:
                sx = -1 if self.x < 0 else 1
                for _ in range(self.CLICK_SLOP + 1 - self.path):
                    self.out.pointer(sx, 0)
                    self.x += sx
            self.out.button(False)
            for key in reversed(self.mods):
                self.out.key(key, False)
        self.down = False

    def end(self):
        self._release()
        if self.x or self.y:
            self.out.pointer(-self.x, -self.y)
        self.reset()


class Engine:
    """Turns cap deflection into output calls. Has no I/O of its own."""

    def __init__(self, out):
        self.out = out
        self.axes = [0] * 6
        self.profile = None
        self.moves = dict(MOVES)
        self.window = (1200, 800)
        self.gesture = None
        self.coast = None
        self.drag = Dragger(out)
        self.next_step = 0.0
        self.lifting = False
        self.clock = 0.0

    def set_profile(self, profile, moves=None, window=None):
        self.stop()
        self.profile = profile
        self.moves = moves or self.moves
        self.window = window or self.window

    def stop(self):
        """End whatever is running and let go of every key and button."""
        self._end(coast=False)
        self.coast = None

    def _end(self, coast=True):
        if self.gesture == "scroll" and coast:
            self.coast = self.velocity
        elif self.gesture == "zoom":
            if self.lifting:
                self.out.key("ctrl", False)
                self.lifting = False
            self.out.pinch_end()
        elif self.gesture in ("pan", "orbit", "look"):
            self.drag.end()
        self.gesture = None

    def _wanted(self):
        p, wanted = self.profile, {}
        for move, function in p.get("moves", {}).items():
            if function == "none":
                continue
            axis, sign = self.moves[move]
            v = sign * shape(self.axes[axis], p.get("deadzone", .08), p.get("curve", 1.6))
            if function.startswith("-"):
                function, v = function[1:], -v
            if v:
                wanted[function] = max(-1.0, min(1.0, wanted.get(function, 0.0) + v))
        return wanted

    def _choose(self, wanted):
        strength = {}
        for function, v in wanted.items():
            g = GESTURE[function]
            strength[g] = max(strength.get(g, 0.0), abs(v))
        if not strength:
            return None
        best = max(strength, key=strength.get)
        # Stay with the current gesture unless another one is clearly stronger.
        if self.gesture in strength and strength[best] < 1.6 * strength[self.gesture]:
            return self.gesture
        return best

    def tick(self, dt):
        """Advance by dt seconds. Returns False when there is nothing left to do."""
        if not self.profile:
            return False
        self.clock += dt
        p = self.profile
        wanted = self._wanted()
        gesture = self._choose(wanted)
        if gesture != self.gesture:
            self._end()
            self.gesture = gesture
            if gesture:
                self.coast = None
        get = lambda name: wanted.get(name, 0.0)
        if gesture == "scroll":
            speed = 120 * p.get("scroll_speed", 25)
            self.velocity = (get("scroll_x") * speed, get("scroll_y") * speed)
            self.out.wheel(self.velocity[0] * dt, self.velocity[1] * dt)
        elif gesture == "zoom":
            zoom = get("zoom") * p.get("zoom_speed", 1.5) * dt
            if p.get("zoom_with", "pinch") == "wheel":
                self.out.wheel(0, zoom * 480)
            elif p.get("zoom_with") == "lift":
                # Ctrl marks the wheel for puckpilot-maps.user.js. It goes down one step
                # earlier because it comes from a different device than the wheel.
                if self.lifting:
                    self.out.wheel(0, zoom * 480)
                else:
                    self.out.key("ctrl", True)
                    self.lifting = True
            else:
                self.out.pinch(zoom, get("rotate") * p.get("rotate_speed", 90) * dt)
        elif gesture in ("pan", "orbit", "look"):
            speed = p.get(gesture + "_speed", 900) * dt
            # The view follows the cap, so the content is dragged the other way.
            self.drag.move(-get(gesture + "_x") * speed, get(gesture + "_y") * speed,
                           p.get("orbit_keys", ["ctrl"]) if gesture == "orbit" else (),
                           max(60, min(300, min(self.window) * .22)))
        elif gesture == "walk":
            v = get("walk")
            if self.clock >= self.next_step:
                self.out.tap("up" if v > 0 else "down")
                slow, fast = p.get("walk_seconds", [1.2, .4])
                self.next_step = self.clock + slow + (fast - slow) * abs(v)
        elif self.coast:
            keep = math.exp(-dt / max(.01, p.get("coast", .3)))
            self.coast = (self.coast[0] * keep, self.coast[1] * keep)
            if math.hypot(*self.coast) < 40 or not p.get("coast", .3):
                self.coast = None
            else:
                self.out.wheel(self.coast[0] * dt, self.coast[1] * dt)
        return bool(gesture or self.coast)


class Output:
    """Virtual mouse, touchpad and keyboard."""

    PAD_W, PAD_H, UNITS = 400, 300, 100       # millimetres, units per millimetre
    NEAR, FAR = 25.0, 220.0                   # finger distance for a pinch

    def __init__(self):
        from evdev import AbsInfo, UInput, ecodes as e
        self.e = e
        self.KEYS = {"ctrl": e.KEY_LEFTCTRL, "shift": e.KEY_LEFTSHIFT, "alt": e.KEY_LEFTALT,
                     "up": e.KEY_UP, "down": e.KEY_DOWN}
        self.mouse = UInput({
            e.EV_KEY: [e.BTN_LEFT, e.BTN_RIGHT, e.BTN_MIDDLE],
            e.EV_REL: [e.REL_X, e.REL_Y, e.REL_WHEEL, e.REL_HWHEEL,
                       e.REL_WHEEL_HI_RES, e.REL_HWHEEL_HI_RES]}, name="Puckpilot mouse")
        self.keyboard = UInput({e.EV_KEY: list(self.KEYS.values())}, name="Puckpilot keyboard")
        w, h, u = self.PAD_W * self.UNITS, self.PAD_H * self.UNITS, self.UNITS
        ax, ay = AbsInfo(0, 0, w, 0, 0, u), AbsInfo(0, 0, h, 0, 0, u)
        self.pad = UInput({
            e.EV_KEY: [e.BTN_LEFT, e.BTN_TOUCH, e.BTN_TOOL_FINGER, e.BTN_TOOL_DOUBLETAP],
            e.EV_ABS: [(e.ABS_X, ax), (e.ABS_Y, ay),
                       (e.ABS_MT_SLOT, AbsInfo(0, 0, 1, 0, 0, 0)),
                       (e.ABS_MT_TRACKING_ID, AbsInfo(0, 0, 65535, 0, 0, 0)),
                       (e.ABS_MT_POSITION_X, ax), (e.ABS_MT_POSITION_Y, ay)]},
            name="Puckpilot touchpad", input_props=[e.INPUT_PROP_POINTER, e.INPUT_PROP_BUTTONPAD])
        self.rest = [0.0, 0.0]
        self.notch = [0, 0]
        self.fingers = None
        self.lifted = 0
        self.track = 0

    def nodes(self):
        return {d.name: d.device.path for d in (self.mouse, self.keyboard, self.pad)}

    def pointer(self, dx, dy):
        if dx:
            self.mouse.write(self.e.EV_REL, self.e.REL_X, dx)
        if dy:
            self.mouse.write(self.e.EV_REL, self.e.REL_Y, dy)
        self.mouse.syn()

    def button(self, down):
        self.mouse.write(self.e.EV_KEY, self.e.BTN_LEFT, int(down))
        self.mouse.syn()

    def key(self, name, down):
        self.keyboard.write(self.e.EV_KEY, self.KEYS[name], int(down))
        self.keyboard.syn()

    def tap(self, name):
        self.key(name, True)
        self.key(name, False)

    def wheel(self, right, up):
        """Scroll in 1/120 notches."""
        e, sent = self.e, False
        for i, (amount, fine, coarse) in enumerate((
                (right, e.REL_HWHEEL_HI_RES, e.REL_HWHEEL), (up, e.REL_WHEEL_HI_RES, e.REL_WHEEL))):
            self.rest[i] += amount
            whole = int(self.rest[i])
            if not whole:
                continue
            self.rest[i] -= whole
            self.mouse.write(e.EV_REL, fine, whole)
            self.notch[i] += whole
            notches = int(self.notch[i] / 120)
            if notches:
                self.notch[i] -= notches * 120
                self.mouse.write(e.EV_REL, coarse, notches)
            sent = True
        if sent:
            self.mouse.syn()

    def _fingers(self, new=False):
        e, (distance, angle) = self.e, self.fingers
        cx, cy = self.PAD_W / 2, self.PAD_H / 2
        dx, dy = math.cos(angle) * distance / 2, math.sin(angle) * distance / 2
        for slot, s in ((0, -1), (1, 1)):
            x, y = round((cx + s * dx) * self.UNITS), round((cy + s * dy) * self.UNITS)
            self.pad.write(e.EV_ABS, e.ABS_MT_SLOT, slot)
            if new:
                self.track = (self.track + 1) % 65535
                self.pad.write(e.EV_ABS, e.ABS_MT_TRACKING_ID, self.track)
            self.pad.write(e.EV_ABS, e.ABS_MT_POSITION_X, x)
            self.pad.write(e.EV_ABS, e.ABS_MT_POSITION_Y, y)
            if slot == 0:
                self.pad.write(e.EV_ABS, e.ABS_X, x)
                self.pad.write(e.EV_ABS, e.ABS_Y, y)
        if new:
            self.pad.write(e.EV_KEY, e.BTN_TOUCH, 1)
            self.pad.write(e.EV_KEY, e.BTN_TOOL_DOUBLETAP, 1)
        self.pad.syn()

    def pinch(self, zoom, degrees):
        """Spread (zoom > 0) or close two fingers and turn them clockwise."""
        if self.lifted:
            self.lifted -= 1
            return
        if self.fingers is None:
            self.fingers = [self.NEAR * 1.5 if zoom > 0 else self.FAR * .85 if zoom < 0
                            else 90.0, 0.0]
            self._fingers(new=True)
            return
        self.fingers[0] *= math.exp(zoom)
        self.fingers[1] += math.radians(degrees)
        if not self.NEAR <= self.fingers[0] <= self.FAR:
            self.pinch_end()        # out of room: lift and put the fingers down again
            self.lifted = 2
            return
        self._fingers()

    def pinch_end(self):
        self.lifted = 0
        if self.fingers is None:
            return
        e = self.e
        for slot in (0, 1):
            self.pad.write(e.EV_ABS, e.ABS_MT_SLOT, slot)
            self.pad.write(e.EV_ABS, e.ABS_MT_TRACKING_ID, -1)
        self.pad.write(e.EV_KEY, e.BTN_TOUCH, 0)
        self.pad.write(e.EV_KEY, e.BTN_TOOL_DOUBLETAP, 0)
        self.pad.syn()
        self.fingers = None

    def close(self):
        for device in (self.mouse, self.keyboard, self.pad):
            device.close()


class DryOutput:
    """Prints what would be sent."""

    def __getattr__(self, name):
        def show(*args):
            print(name, *(round(a, 2) if isinstance(a, float) else a for a in args), flush=True)
        return show

    def nodes(self):
        return {}


def connect():
    for path in SOCKETS:
        s = socket.socket(socket.AF_UNIX)
        try:
            s.connect(path)
            return s
        except OSError:
            s.close()
    raise ConnectionError("cannot reach spacenavd; is the service running?")


class Reader:
    """Splits the driver's byte stream into (type, values) messages."""

    def __init__(self):
        self.data = b""

    def feed(self, data):
        self.data += data
        while len(self.data) >= 32:
            m = struct.unpack("=8i", self.data[:32])
            self.data = self.data[32:]
            yield m[0], m[1:7]


def mouse_present():
    for path in glob.glob("/sys/class/input/input*/id/vendor"):
        try:
            with open(path) as f:
                if f.read().strip() == "256f":
                    return True
        except OSError:
            pass
    return False


KWIN_SCRIPT = """
var current = null;
function report() {
    var w = current;
    callDBus("%s", "/", "%s", "Window",
             w ? String(w.resourceClass) : "", w ? String(w.caption) : "",
             w ? String(Math.round(w.frameGeometry.width)) : "0",
             w ? String(Math.round(w.frameGeometry.height)) : "0");
}
function activated(w) {
    if (current) { try { current.captionChanged.disconnect(report); } catch (e) {} }
    current = w;
    if (w) w.captionChanged.connect(report);
    report();
}
workspace.windowActivated.connect(activated);
activated(workspace.activeWindow);
""" % (BUS, BUS)


class KWin:
    """Learns the active window from a small KWin script and tunes our mouse."""

    def __init__(self, on_window):
        import dbus
        import dbus.service
        from dbus.mainloop.glib import DBusGMainLoop
        DBusGMainLoop(set_as_default=True)
        self.dbus, self.bus = dbus, dbus.SessionBus()

        class Listener(dbus.service.Object):
            @dbus.service.method(BUS, in_signature="ssss")
            def Window(self, app, title, width, height):
                on_window(str(app), str(title), int(width), int(height))

        if self.bus.request_name(BUS, 4) != 1:      # 4: do not queue
            raise RuntimeError("Puckpilot is already running")
        self.listener = Listener(self.bus, "/")
        self.scripting = dbus.Interface(self.bus.get_object("org.kde.KWin", "/Scripting"),
                                        "org.kde.kwin.Scripting")
        self.scripting.unloadScript("puckpilot")
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
            f.write(KWIN_SCRIPT)
        self.file = f.name
        number = self.scripting.loadScript(self.file, "puckpilot", signature="ss")
        # Asynchronous: the script calls us back while it starts.
        dbus.Interface(self.bus.get_object("org.kde.KWin", f"/Scripting/Script{number}"),
                       "org.kde.kwin.Script").run(
            reply_handler=lambda *a: None,
            error_handler=lambda err: print("KWin script failed:", err, file=sys.stderr))

    def flat_pointer(self, node):
        """Turn pointer acceleration off for our own mouse. True once done."""
        path = "/org/kde/KWin/InputDevice/" + os.path.basename(node)
        try:
            props = self.dbus.Interface(self.bus.get_object("org.kde.KWin", path),
                                        "org.freedesktop.DBus.Properties")
            name = "org.kde.KWin.InputDevice"
            if props.Get(name, "name") != "Puckpilot mouse":
                return False
            props.Set(name, "pointerAccelerationProfileFlat", True)
            props.Set(name, "pointerAcceleration", self.dbus.Double(0.0))
            return True
        except self.dbus.DBusException:
            return False

    def close(self):
        try:
            self.scripting.unloadScript("puckpilot")
        except self.dbus.DBusException:
            pass
        os.unlink(self.file)


class App:
    def __init__(self, config, calibration, out):
        self.paths = (config, calibration)
        self.stamp = self._stamp()
        self.settings = Settings(config, calibration)
        self.out = out
        self.engine = Engine(out)
        self.enabled = True
        self.street = False
        self.window = ("", "", 1200, 800)
        self.name = None
        self.running = False
        self.last_event = self.last_tick = 0.0
        self.sock = None
        self.reader = Reader()

    def _stamp(self):
        return [os.path.getmtime(p) if os.path.exists(p) else 0 for p in self.paths]

    def notify(self, text):
        print(text, flush=True)
        try:
            subprocess.Popen(["notify-send", "-a", "Puckpilot", "-t", "1500", "-e",
                              "Puckpilot", text], stderr=subprocess.DEVNULL)
        except OSError:
            pass

    def refresh(self, force=False):
        app, title, w, h = self.window
        name = self.settings.profile_for(app, title) if self.enabled else "off"
        if name in ("map", "earth") and self.street and "street" in self.settings.profiles:
            name = "street"
        if name != self.name or force:
            self.name = name
            print("profile:", name, flush=True)
            self.engine.set_profile(self.settings.profiles.get(name), self.settings.moves)
        self.engine.window = (w or 1200, h or 800)

    def on_window(self, app, title, w, h):
        if app != self.window[0]:
            self.engine.stop()
        self.window = (app, title, w, h)
        self.refresh()

    def on_button(self, number):
        action = self.settings.buttons.get(str(number))
        if action == "toggle":
            self.enabled = not self.enabled
            self.refresh()
            self.notify("On" if self.enabled else "Off")
        elif action == "street" and self.name in ("map", "earth", "street"):
            self.street = not self.street
            self.refresh()
            self.notify("Street View controls" if self.street else "Map controls")

    def on_data(self, fd, condition):
        from gi.repository import GLib
        try:
            data = self.sock.recv(4096)
        except OSError:
            data = b""
        if not data:
            print("lost the driver, retrying", file=sys.stderr)
            self.engine.axes = [0] * 6
            self.engine.stop()
            self.sock.close()
            self.sock = None
            return False
        for kind, values in self.reader.feed(data):
            if kind == 0:
                self.engine.axes = list(values)
                self.last_event = time.monotonic()
            elif kind == 1:
                self.on_button(values[0])
        if not self.running and any(self.engine.axes) and self.engine.profile:
            self.running, self.last_tick = True, time.monotonic()
            GLib.timeout_add(int(TICK * 1000), self.on_tick)
        return True

    def on_tick(self):
        now = time.monotonic()
        dt, self.last_tick = min(.05, now - self.last_tick), now
        # The mouse may vanish mid-movement; do not keep moving forever.
        if any(self.engine.axes) and now - self.last_event > 1:
            self.last_event = now
            if not mouse_present():
                self.engine.axes = [0] * 6
                self.engine.stop()
        self.running = self.engine.tick(dt)
        return self.running

    def on_second(self):
        from gi.repository import GLib
        if self.sock is None:
            try:
                self.sock = connect()
                self.reader = Reader()
                GLib.io_add_watch(self.sock.fileno(), GLib.IO_IN | GLib.IO_HUP, self.on_data)
                print("connected to spacenavd", flush=True)
            except ConnectionError:
                pass
        stamp = self._stamp()
        if stamp != self.stamp:
            self.stamp = stamp
            try:
                self.settings = Settings(*self.paths)
                self.refresh(force=True)
                print("settings reloaded", flush=True)
            except (ValueError, KeyError, TypeError, re.error, OSError) as error:
                print("settings not reloaded:", error, file=sys.stderr, flush=True)
        return True

    def run(self):
        from gi.repository import GLib, GLibUnix
        kwin = KWin(self.on_window)
        loop = GLib.MainLoop()
        try:
            tries = iter(range(20))
            node = self.out.nodes().get("Puckpilot mouse")
            if node:
                GLib.timeout_add(250, lambda: not kwin.flat_pointer(node)
                                 and next(tries, None) is not None)
            self.on_second()
            GLib.timeout_add(1000, self.on_second)
            for s in (signal.SIGINT, signal.SIGTERM):
                GLibUnix.signal_add(GLib.PRIORITY_HIGH, s, loop.quit)
            loop.run()
        finally:
            self.engine.stop()
            self.out.close()
            kwin.close()


def deflections(sock, seconds):
    """Collect the strongest value of each axis for a while."""
    peak, reader, end = [0] * 6, Reader(), time.monotonic() + seconds
    while (left := end - time.monotonic()) > 0:
        sock.settimeout(left)
        try:
            data = sock.recv(4096)
        except TimeoutError:
            break
        if not data:
            raise ConnectionError("the driver closed the connection")
        for kind, values in reader.feed(data):
            if kind == 0:
                peak = [v if abs(v) > abs(p) else p for v, p in zip(values, peak)]
    return peak


def calibrate(path):
    steps = [("slide_x", "SLIDE the cap to the RIGHT"),
             ("slide_y", "SLIDE the cap AWAY from you"),
             ("lift", "PULL the cap UP"),
             ("tilt_x", "TILT the cap to the RIGHT"),
             ("tilt_y", "TILT the cap AWAY from you"),
             ("twist", "TWIST the cap CLOCKWISE")]
    found = {}
    for name, text in steps:
        while True:
            input(f"\n{text}: press Enter, then do it within 3 seconds. ")
            with connect() as sock:
                peak = deflections(sock, 3)
            axis = max(range(6), key=lambda i: abs(peak[i]))
            if abs(peak[axis]) < 60:
                print("  Hardly any movement, once more please.")
            elif axis in (a for a, _ in found.values()):
                print("  That looked like an earlier movement, once more please.")
            else:
                found[name] = (axis, 1 if peak[axis] > 0 else -1)
                print("  Got it.")
                break
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write("# Written by 'puckpilot.py calibrate': axis number and direction\n[moves]\n")
        f.writelines(f"{n} = [{a}, {s}]\n" for n, (a, s) in found.items())
    print("\nSaved to", path)


def monitor():
    print("Move the cap or press a button; Ctrl+C stops.")
    reader = Reader()
    with connect() as sock:
        while data := sock.recv(4096):
            for kind, v in reader.feed(data):
                if kind == 0:
                    print("  ".join(f"{m} {s * v[a]:+4d}" for m, (a, s) in MOVES.items()))
                elif kind == 1:
                    print("button", v[0])


def main():
    own = os.path.join(CONFIG_DIR, "config.toml")
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("command", nargs="?", default="run",
                        choices=("run", "calibrate", "monitor"))
    parser.add_argument("--config", default=own if os.path.exists(own)
                        else os.path.join(HERE, "config.toml"))
    parser.add_argument("--dry-run", action="store_true", help="print input, do not send it")
    args = parser.parse_args()
    calibration = os.path.join(CONFIG_DIR, "calibration.toml")
    try:
        if args.command == "calibrate":
            calibrate(calibration)
        elif args.command == "monitor":
            monitor()
        else:
            App(args.config, calibration, DryOutput() if args.dry_run else Output()).run()
    except KeyboardInterrupt:
        print()
    except (ConnectionError, RuntimeError) as error:
        sys.exit(f"puckpilot: {error}")


if __name__ == "__main__":
    main()
