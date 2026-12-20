"""Per-render parameter overrides: validated, in memory only, reported."""
import os, sys, json, tempfile, unittest

BIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "farm")
sys.path.insert(0, BIN)
import farm_remap as R    # noqa: E402


class FakeParm:
    def __init__(self, v): self.v = v
    def unexpandedString(self): return self.v
    def set(self, x): self.v = x


class FakeHou:
    def __init__(self): self.p = {"/stage/m/tex/file": FakeParm("/run/media/me/T9/p/tex/a.png")}
    def parm(self, path): return self.p.get(path)


class Remap(unittest.TestCase):
    def write(self, items):
        f = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False); json.dump(items, f); f.close(); self.addCleanup(os.remove, f.name); return f.name

    def test_apply_sets_only_what_was_asked_and_logs_it(self):
        h, log = FakeHou(), []
        n = R.apply(h, R.load(self.write([{"node": "/stage/m/tex", "parm": "file", "value": "$HIP/tex/a.png"}])), log.append)
        self.assertEqual(n, 1); self.assertEqual(h.p["/stage/m/tex/file"].v, "$HIP/tex/a.png"); self.assertIn("->", log[0]); self.assertIn("no file is changed", log[0])

    def test_missing_parameter_is_reported_not_guessed(self):
        log = []; self.assertEqual(R.apply(FakeHou(), [{"node": "/stage/nope", "parm": "file", "value": "x"}], log.append), 0); self.assertIn("does not exist", log[0])

    def test_bad_entries_are_rejected(self):
        for bad in ({"node": "stage/x", "parm": "p", "value": "v"}, {"node": "/a;rm", "parm": "p", "value": "v"}, {"node": "/a", "parm": "p q", "value": "v"}, {"node": "/a", "parm": "p", "value": "a\nb"}, {"node": "/a", "parm": "p", "value": 5}):
            with self.assertRaises(ValueError): R.load(self.write([bad]))

    def test_no_file_means_no_overrides(self):
        os.environ.pop("ORGRID_REMAP_FILE", None); self.assertEqual(R.load(), [])


if __name__ == "__main__":
    unittest.main()
