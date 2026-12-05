"""Stalled-machine removal, lock-screen plumbing, TOPs/DAG submit - Deadline and ssh are mocked."""
import importlib.machinery, importlib.util, json, os, shutil, sys, tempfile, unittest

BIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "farm")
loader = importlib.machinery.SourceFileLoader("farm_ui2", os.path.join(BIN, "farm-ui"))
ui = importlib.util.module_from_spec(importlib.util.spec_from_loader("farm_ui2", loader)); loader.exec_module(ui)


class Machines(unittest.TestCase):
    def setUp(self):
        self.calls = []
        ui.dl = lambda *a: (self.calls.append(a), "JobID=" + "b" * 24)[1]
        self.tmp = tempfile.mkdtemp(); ui.FARM = self.tmp; os.makedirs(self.tmp + "/hosts")
        ui.LOCKDIR, ui.CMDDIR = self.tmp + "/lock", self.tmp + "/cmd"
        ui.STATE["workers"] = [{"name": "live1", "live": True, "state": "Idle", "rendering": []},
                               {"name": "busy", "live": False, "state": "Rendering", "rendering": [{"job": "x"}]},
                               {"name": "gone", "live": False, "state": "Offline", "rendering": []},
                               {"name": "stale", "live": False, "state": "Idle", "rendering": []}]
        open(self.tmp + "/hosts/gone", "w").write("gone 1 x")

    def tearDown(self): shutil.rmtree(self.tmp, ignore_errors=True)

    def test_remove_only_stalled(self):
        r = ui.remove_workers(["live1", "busy", "gone", "../etc", "nope"])
        self.assertEqual(r["removed"], ["gone"])
        self.assertEqual(sorted(x["name"] for x in r["refused"]), ["../etc", "busy", "live1", "nope"])
        self.assertIn(("-DeleteSlave", "gone"), self.calls)
        self.assertFalse(any(c[:2] == ("-DeleteSlave", "live1") for c in self.calls))
        self.assertFalse(os.path.exists(self.tmp + "/hosts/gone"))
        self.assertNotIn("gone", [w["name"] for w in ui.STATE["workers"]])

    def test_stale_idle_counts_as_stalled(self):
        self.assertTrue(ui.is_stalled({"live": False, "state": "Idle", "rendering": []}))
        self.assertFalse(ui.is_stalled({"live": True, "state": "Offline", "rendering": []}))

    def test_lock_flags_and_beacon_while_locked(self):
        orig = ui.subprocess.run; self.addCleanup(setattr, ui.subprocess, 'run', orig)
        ui.subprocess.run = lambda *a, **k: None
        self.assertEqual(ui.lock_machines("../x", "lock"), {"error": "bad request"})
        self.assertEqual(ui.lock_machines("live1", "lock")["hosts"], ["live1"]); self.assertTrue(ui.is_locked("live1"))
        self.assertEqual(ui.beacon("live1", "identify")["via"], "lock")           # buttons still work while locked
        self.assertEqual(json.load(open(self.tmp + "/cmd/live1"))["mode"], "identify")
        ui.lock_machines("all", "unlock"); self.assertFalse(ui.is_locked("live1"))

    def test_tops_and_dag_submit(self):
        d = tempfile.mkdtemp(dir=ui.HOME); self.addCleanup(shutil.rmtree, d, True)
        hip = d + "/s.hipnc"; open(hip, "w").close()
        ui.load_meta = lambda: {}; ui.save_meta = lambda m: None; ui.hfs_hosts = lambda: {"hfs22.0.466": ["live1"]}
        self.assertEqual(ui.submit_tops({"scene": hip, "node": "/obj/t/x;rm"})["error"][:8], "TOP node")
        self.assertIn("id", ui.submit_tops({"scene": hip, "node": "/obj/topnet1/x", "hfs": "hfs22.0.466"}))
        self.assertIn("farm-tops cook", self.calls[-1][self.calls[-1].index("-arguments") + 1])
        r = ui.submit_dag({"name": "p", "tasks": [{"id": "a", "command": "true"}, {"id": "b", "command": "true", "deps": ["a"]}]})
        self.assertTrue(r["ok"]); self.assertIn("JobDependencies=" + "b" * 24, [x for c in self.calls for x in c])
        self.assertIn("error", ui.submit_dag({"tasks": [{"id": "a", "command": "x", "outputs": ["/etc/passwd"]}]}))
        self.assertIn("cycle", ui.submit_dag({"tasks": [{"id": "a", "command": "x", "deps": ["b"]}, {"id": "b", "command": "x", "deps": ["a"]}]})["error"])


if __name__ == "__main__":
    unittest.main()
