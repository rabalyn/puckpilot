"""Checks what libinput (and so KDE) makes of the virtual devices.

The devices are grabbed first, so nothing reaches the desktop.
"""
import ctypes as C, fcntl, os, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from puckpilot import Engine, Output, Settings
li, ud = C.CDLL("libinput.so.10"), C.CDLL("libudev.so.1")
OPEN, CLOSE = C.CFUNCTYPE(C.c_int, C.c_char_p, C.c_int, C.c_void_p), C.CFUNCTYPE(None, C.c_int, C.c_void_p)
def _open(path, flags, _):
    fd = os.open(path, flags); fcntl.ioctl(fd, 0x40044590, 1); return fd
class Iface(C.Structure): _fields_ = [("o", OPEN), ("c", CLOSE)]
iface = Iface(OPEN(_open), CLOSE(lambda fd, _: os.close(fd)))
def fn(name, res, *args):
    f = getattr(li, name); f.restype, f.argtypes = res, args; return f
P = C.c_void_p
ud.udev_new.restype = P
create = fn("libinput_path_create_context", P, P, P, P); add = fn("libinput_path_add_device", P, P, C.c_char_p)
dispatch = fn("libinput_dispatch", C.c_int, P); get = fn("libinput_get_event", P, P)
kind = fn("libinput_event_get_type", C.c_int, P); destroy = fn("libinput_event_destroy", None, P)
gest = fn("libinput_event_get_gesture_event", P, P); scale = fn("libinput_event_gesture_get_scale", C.c_double, P)
angle = fn("libinput_event_gesture_get_angle_delta", C.c_double, P)
ptr = fn("libinput_event_get_pointer_event", P, P); v120 = fn("libinput_event_pointer_get_scroll_value_v120", C.c_double, P, C.c_int)
NAMES = {300: "key", 400: "motion", 402: "button", 403: "axis", 404: "wheel", 405: "finger", 800: "swipe",
         803: "pinch_begin", 804: "pinch", 805: "pinch_end", 806: "hold_begin", 807: "hold_end"}

out = Output(); time.sleep(.7)
ctx = create(C.addressof(iface), None, ud.udev_new())
for name, node in out.nodes().items():
    assert add(ctx, node.encode()), f"libinput refused {name}"

def play(profile, axes, seconds):
    engine = Engine(out); s = Settings(os.path.join(os.path.dirname(__file__), "..", "config.toml"))
    engine.set_profile(s.profiles[profile]); engine.axes = axes
    seen, total = {}, {"scale": 1.0, "angle": 0.0, "v120": 0.0}
    last, end = 1.0, time.monotonic() + seconds
    stopped = False
    while time.monotonic() < end + .4:
        if time.monotonic() < end: engine.tick(.01)
        elif not stopped: engine.stop(); stopped = True
        time.sleep(.01); dispatch(ctx)
        while ev := get(ctx):
            k = NAMES.get(kind(ev), kind(ev)); seen[k] = seen.get(k, 0) + 1
            if k == "pinch_begin": last = 1.0
            if k == "pinch":
                now = scale(gest(ev)); total["scale"] *= now / last; last = now; total["angle"] += angle(gest(ev))
            if k == "wheel": total["v120"] += v120(ptr(ev), 0)
            destroy(ev)
    seen.pop(1, None); return seen, {k: round(v, 2) for k, v in total.items()}

if __name__ == "__main__":
    for title, profile, axes in (("scroll", "glide", [0, 0, 250, 0, 0, 0]), ("zoom in", "glide", [0, -350, 0, 0, 0, 0]),
                                 ("zoom out", "glide", [0, 350, 0, 0, 0, 0]), ("rotate", "glide", [0, 0, 0, 0, -350, 0]),
                                 ("map pan", "map", [350, 0, 0, 0, 0, 0]), ("map orbit", "map", [0, 0, 0, 0, -350, 0]),
                                 ("street walk", "street", [0, 0, 350, 0, 0, 0])):
        print(f"{title:12}", *play(profile, axes, 2.5))
