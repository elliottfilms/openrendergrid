"""Backend logic tests: farm-ui is imported as a module (no server starts) and Deadline calls are mocked."""
import bz2, importlib.machinery, importlib.util, os, shutil, sys, tempfile, unittest

BIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "farm")
loader = importlib.machinery.SourceFileLoader("farm_ui", os.path.join(BIN, "farm-ui"))
spec = importlib.util.spec_from_loader("farm_ui", loader)
ui = importlib.util.module_from_spec(spec)
loader.exec_module(ui)


class SubmitTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        ui.dl = lambda *a: (self.calls.append(a), "JobID=" + "a" * 24)[1]
        ui.save_meta = lambda m: None
        ui.load_meta = lambda: {}
        ui.hfs_hosts = lambda: {"hfs22.0.387": ["m1", "m2", "m3"], "hfs22.0.466": ["m1", "m2"]}
        ui.STATE["workers"] = [{"name": n, "live": True, "gpu": "1"} for n in ("m1", "m2", "m3")]
        self.d = tempfile.mkdtemp(dir=ui.HOME)
        self.scene = os.path.join(self.d, "s.hipnc")
        open(self.scene, "w").close()
        self.base = {"scene": self.scene, "rop": "/out/r", "f1": 1, "f2": 4, "chunk": 2, "hfs": "hfs22.0.387", "parm": "picture",
                     "raw": "$HIP/o/x.$F4.exr", "out": self.d + "/o/x.0001.exr", "hasFrame": True}

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def args(self):
        a = self.calls[-1]
        return a[a.index("-arguments") + 1]

    def test_redirect_needs_frame_number(self):
        r = ui.submit(dict(self.base, outDir=self.d + "/out", nameTpl="shot.exr"))
        self.assertIn("frame number", r["error"])
        self.assertFalse(self.calls)

    def test_node_output_without_frame_number_blocked(self):
        r = ui.submit(dict(self.base, hasFrame=False))
        self.assertIn("no frame number", r["error"])

    def test_redirect_uses_validating_wrapper_and_creates_folder(self):
        r = ui.submit(dict(self.base, outDir=self.d + "/out", nameTpl="shot.$F3.exr"))
        self.assertEqual(r["id"], "a" * 24)
        self.assertIn("farm-render-rop", self.args())
        self.assertIn("shot.$F3.exr", self.args())
        self.assertTrue(os.path.isdir(self.d + "/out"))

    def test_plain_job_goes_through_wrapper_with_empty_override(self):
        ui.submit(dict(self.base))
        self.assertIn("farm-render-rop", self.args())
        self.assertNotIn("hrender", self.args())

    def test_no_parm_falls_back_to_hrender(self):
        ui.submit(dict(self.base, parm="", raw="", out=""))
        self.assertIn("hrender", self.args())

    def test_home_is_set_inside_the_job(self):
        ui.submit(dict(self.base))
        self.assertIn("export HOME=", self.args())

    def test_whitelist_when_version_missing_on_some_machines(self):
        ui.submit(dict(self.base, hfs="hfs22.0.466"))
        a = self.calls[-1]
        self.assertEqual(a[a.index("-prop") + 1], "Whitelist=m1,m2")

    def test_no_whitelist_when_everyone_has_it(self):
        ui.submit(dict(self.base))
        self.assertFalse([a for a in self.calls[-1] if str(a).startswith("Whitelist=")])      # (resilience properties are always present; only the machine list matters here)

    def test_scene_must_be_in_home(self):
        self.assertIn("home", ui.submit(dict(self.base, scene="/etc/passwd"))["error"])


class ExistingTests(unittest.TestCase):
    def test_counts_matching_files(self):
        d = tempfile.mkdtemp(dir=ui.HOME)
        try:
            for n in ("a.0001.exr", "a.0002.exr", "other.txt"):
                open(os.path.join(d, n), "w").close()
            self.assertEqual(ui.existing(d, "a.$F4.exr")["count"], 2)
            self.assertEqual(ui.existing(d, "a.exr")["count"], 0)   # no frame variable -> nothing to warn about here
        finally:
            shutil.rmtree(d, ignore_errors=True)


class JobLogTests(unittest.TestCase):
    def test_tail_and_path_guard(self):
        d = tempfile.mkdtemp()
        try:
            good = os.path.join(d, "r.bz2")
            with bz2.open(good, "wt") as fh:
                fh.write("\n".join(f"line {i}" for i in range(50)))
            old = ui.REPORTS
            ui.REPORTS = d
            ui.dl = lambda *a: good + "\n/etc/evil.bz2\n"
            r = ui.joblog("b" * 24, tail=3)
            ui.REPORTS = old
            self.assertEqual(r["text"], "line 47\nline 48\nline 49")
            self.assertEqual(r["reports"], 1)            # the path outside the reports folder was ignored
            self.assertIn("bad job id", ui.joblog("../../x")["error"])
        finally:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
