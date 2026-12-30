import os, struct, sys, tempfile, unittest
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
from puckpilot import App, Engine, Reader, Settings, shape

class Recorder:
    def __init__(self): self.calls, self.held, self.pos, self.clicks = [], set(), [0, 0], 0; self.path = 0
    def nodes(self): return {}
    def pointer(self, x, y): self.pos[0] += x; self.pos[1] += y; self.path += abs(x) + abs(y); self.calls.append(("pointer", x, y))
    def button(self, down):
        if down: self.path = 0; self.held.add("btn")
        else: self.clicks += self.path <= 8; self.held.discard("btn")
        self.calls.append(("button", down))
    def key(self, k, down): (self.held.add if down else self.held.discard)(k); self.calls.append(("key", k, down))
    def tap(self, k): self.calls.append(("tap", k))
    def wheel(self, x, y): self.calls.append(("wheel", x, y))
    def pinch(self, z, a): self.held.add("pinch"); self.calls.append(("pinch", z, a))
    def pinch_end(self): self.held.discard("pinch")
    def named(self, n): return [c for c in self.calls if c[0] == n]

CONFIG = os.path.join(ROOT, "config.toml")
def engine(profile):
    out = Recorder(); e = Engine(out); e.set_profile(Settings(CONFIG).profiles[profile]); return e, out
def run(e, axes, n):
    e.axes = axes
    for _ in range(n): alive = e.tick(.01)
    return alive
REST = [0] * 6

class Tests(unittest.TestCase):
    def test_shape(self):
        self.assertEqual(shape(20, .08, 1.6), 0); self.assertEqual(shape(350, .08, 1.6), 1)
        self.assertEqual(shape(-900, .08, 1.6), -1); self.assertLess(shape(100, .08, 1.6), shape(200, .08, 1.6))
    def test_scroll_faster_and_coasts_to_a_stop(self):
        e, a = engine("glide"); run(e, [0, 0, 150, 0, 0, 0], 50)
        f, b = engine("glide"); run(f, [0, 0, 350, 0, 0, 0], 50)
        self.assertGreater(b.calls[-1][2], a.calls[-1][2] * 2)
        n = len(b.calls); self.assertTrue(run(f, REST, 5)); self.assertGreater(len(b.calls), n)
        self.assertFalse(run(f, REST, 500))
    def test_pan_direction_returns_pointer_and_never_clicks(self):
        for n in (1, 2, 3, 5, 20, 37, 400):
            for axes in ([350, 0, 0, 0, 0, 0], [60, 0, 0, 0, 0, 0], [-200, 0, 300, 0, 0, 0]):
                e, out = engine("map"); run(e, axes, n); run(e, REST, 3)
                self.assertEqual((out.held, out.pos, out.clicks), (set(), [0, 0], 0), (n, axes))
        e, out = engine("map"); run(e, [350, 0, 0, 0, 0, 0], 10); self.assertLess(out.pos[0], 0)
    def test_pan_stays_near_the_pointer(self):
        e, out = engine("map"); e.axes = [350, 0, 350, 0, 0, 0]
        for _ in range(1000): e.tick(.01); self.assertLess(max(map(abs, out.pos)), 330)
    def test_orbit_holds_and_releases_ctrl(self):
        e, out = engine("map"); run(e, [0, 0, 0, 0, -350, 0], 10); self.assertEqual(out.held, {"ctrl", "btn"})
        e.set_profile(None); self.assertEqual(out.held, set()); self.assertEqual(out.pos, [0, 0])
    def test_switching_gestures_releases_the_old_one(self):
        e, out = engine("map"); run(e, [350, 0, 0, 0, 0, 0], 20); run(e, [100, -350, 0, 0, 0, 0], 3)
        self.assertEqual(out.held, {"ctrl"}); self.assertTrue(out.named("wheel")); self.assertGreater(out.named("wheel")[-1][2], 0)
    def test_gesture_does_not_flicker(self):
        e, out = engine("map"); run(e, [200, 0, 0, 0, 0, 0], 10); n = len(out.named("button"))
        run(e, [200, -220, 0, 0, 0, 0], 5); self.assertEqual(e.gesture, "pan"); self.assertEqual(len(out.named("button")), n)
    def test_walk_rate(self):
        for axes, key, low, high in (([0, 0, 350, 0, 0, 0], "up", 10, 13), ([0, 0, -120, 0, 0, 0], "down", 4, 6)):
            e, out = engine("street"); run(e, axes, 480); taps = out.named("tap")
            self.assertTrue(low <= len(taps) <= high, len(taps)); self.assertEqual({t[1] for t in taps}, {key})
    def test_pinch_and_rotate_together(self):
        e, out = engine("glide"); run(e, [0, -350, 0, 0, -300, 0], 5); _, z, a = out.calls[-1]; self.assertTrue(z > 0 and a > 0)
        run(e, REST, 1); self.assertEqual(out.held, set())
    def test_lift_marks_wheel_with_ctrl(self):
        e, out = engine("map"); run(e, [0, 350, 0, 0, 0, 0], 10)
        self.assertEqual(out.calls[0], ("key", "ctrl", True)); self.assertEqual(out.calls[1][0], "wheel")
        self.assertLess(out.calls[1][2], 0); self.assertEqual(out.held, {"ctrl"})
        run(e, REST, 1); self.assertEqual(out.held, set())
        run(e, [0, -350, 0, 0, 0, 0], 5); self.assertGreater(out.calls[-1][2], 0); e.stop(); self.assertEqual(out.held, set())
    def test_window_rules(self):
        s = Settings(CONFIG)
        for app, title, want in (("zen", "Berlin - Google Maps — Zen Browser", "map"), ("chromium", "Google Earth", "earth"),
                                 ("zen", "News", "glide"), ("blender", "Blender", "off"), ("", "", "off")):
            self.assertEqual(s.profile_for(app, title), want)
    def test_bad_settings_are_refused(self):
        for text in ('[profiles.x]\nmoves={slide_x="fly"}', '[profiles.x]\nmoves={jump="zoom"}', '[[windows]]\nprofile="nope"', '[profiles.x]\ndeadzone=1.0', '[profiles.x]\nzoom_with="up"'):
            with tempfile.NamedTemporaryFile("w", suffix=".toml") as f:
                f.write(text); f.flush(); self.assertRaises(ValueError, Settings, f.name)
    def test_calibration(self):
        with tempfile.NamedTemporaryFile("w", suffix=".toml") as f:
            f.write("[moves]\nslide_x=[2,-1]\n"); f.flush(); self.assertEqual(Settings(CONFIG, f.name).moves["slide_x"], (2, -1))
    def test_reader_split_messages(self):
        r = Reader(); d = struct.pack("=8i", 0, 1, 2, 3, 4, 5, 6, 9) + struct.pack("=8i", 1, 0, 1, 0, 0, 0, 0, 0)
        got = [m for i in range(0, 64, 7) for m in r.feed(d[i:i + 7])]
        self.assertEqual(got, [(0, (1, 2, 3, 4, 5, 6)), (1, (0, 1, 0, 0, 0, 0))])
    def test_buttons(self):
        a = App(CONFIG, None or "/nonexistent", Recorder()); a.notify = lambda t: None
        a.on_window("zen", "x - Google Maps", 1000, 800); self.assertEqual(a.name, "map")
        a.on_button(1); self.assertEqual(a.name, "street"); a.on_button(0); self.assertEqual(a.name, "off")
        a.on_button(0); a.on_button(1); self.assertEqual(a.name, "map")
        a.on_window("steam", "Steam", 1, 1); a.on_button(1); self.assertFalse(a.street)

if __name__ == "__main__": unittest.main()
