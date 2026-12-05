import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "farm"))
import farm_idle as idle


class Result:
    def __init__(self, out): self.stdout = out


class HoursTests(unittest.TestCase):
    def test_plain_window(self):
        self.assertTrue(idle.in_hours(10, [9, 17])); self.assertFalse(idle.in_hours(17, [9, 17]))

    def test_wraps_midnight(self):
        for h, want in ((19, True), (23, True), (0, True), (7, True), (8, False), (12, False), (18, False)):
            self.assertEqual(idle.in_hours(h, [19, 8]), want, h)

    def test_none(self):
        self.assertFalse(idle.in_hours(3, None))


class GuardTests(unittest.TestCase):
    def guard(self, **kw):
        return idle.Guard(dict(idle.DEFAULTS, **kw))

    def test_unknown_idle_never_acts(self):
        g = self.guard(); self.assertIsNone(g.step(None, 12)); self.assertFalse(g.yielded)

    def test_yields_when_user_active_then_resumes_after_quiet(self):
        g = self.guard()
        self.assertEqual(g.step(3, 12), "yield")
        self.assertIsNone(g.step(3, 12))            # still active: no repeat action
        self.assertIsNone(g.step(120, 12))          # quiet but not long enough (hysteresis)
        self.assertEqual(g.step(400, 12), "resume")
        self.assertIsNone(g.step(400, 12))

    def test_idle_machine_keeps_rendering(self):
        g = self.guard()
        for idle_s in (60, 600, 3600): self.assertIsNone(g.step(idle_s, 12))

    def test_quiet_hours_override(self):
        g = self.guard(quiet_hours=[19, 8])
        self.assertIsNone(g.step(1, 22))            # night: render even though someone is at the keyboard
        g2 = self.guard(quiet_hours=[19, 8]); g2.step(1, 12)
        self.assertEqual(g2.step(1, 20), "resume")  # evening starts while yielded -> go back to rendering


class IdleReadTests(unittest.TestCase):
    def test_parses_gdbus(self):
        self.assertAlmostEqual(idle.get_idle_seconds(run=lambda *a, **k: Result("(uint64 252561,)\n"), env={}), 252.561)

    def test_unparseable_is_none(self):
        self.assertIsNone(idle.get_idle_seconds(run=lambda *a, **k: Result("Error"), env={}))

    def test_exception_is_none(self):
        def boom(*a, **k): raise FileNotFoundError()
        self.assertIsNone(idle.get_idle_seconds(run=boom, env={}))

    def test_config_defaults_when_missing(self):
        self.assertEqual(idle.load_config("/nonexistent.json"), idle.DEFAULTS)


if __name__ == "__main__":
    unittest.main()
