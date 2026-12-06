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


class PathSafety(unittest.TestCase):
    def test_symlink_and_traversal_rejected(self):
        d = tempfile.mkdtemp(dir=ui.HOME); self.addCleanup(shutil.rmtree, d, True)
        os.symlink("/etc", d + "/escape")
        self.assertFalse(ui.under_home(d + "/escape/passwd"))           # symlink out of home
        self.assertFalse(ui.under_home(d + "/../../../etc/passwd"))     # traversal
        self.assertFalse(ui.under_home("relative/path")); self.assertFalse(ui.under_home("/etc/passwd")); self.assertFalse(ui.under_home("/x\0y"))
        self.assertTrue(ui.under_home(d + "/new/file.exr"))             # not-yet-existing output inside home is fine
        ui.dl = lambda *a: "JobID=" + "c" * 24
        self.assertIn("error", ui.submit_dag({"tasks": [{"id": "a", "command": "x", "outputs": [d + "/escape/out.bgeo"]}]}))


class Placement(unittest.TestCase):
    def test_vram_requirement_enforced_and_whitelisted(self):
        calls = []
        ui.dl = lambda *a: (calls.append(a), "JobID=" + "d" * 24)[1]
        ui.hfs_hosts = lambda: {"hfs22.0.466": ["big", "small"]}
        ui.STATE["workers"] = [{"name": "big", "live": True, "cores": "16", "ram_gb": "64", "gpu": "1", "vram_mb": "24576"},
                               {"name": "small", "live": True, "cores": "8", "ram_gb": "32", "gpu": "1", "vram_mb": "8192"}]
        tmp = tempfile.mkdtemp(); ui.FARM = tmp; self.addCleanup(shutil.rmtree, tmp, True)
        r = ui.submit_dag({"tasks": [{"id": "ai", "command": "true", "gpu": 1, "vram_gb": 24, "software": "hfs22.0.466"}]})
        self.assertTrue(r["ok"]); self.assertIn("Whitelist=big", calls[-1])
        r = ui.submit_dag({"tasks": [{"id": "huge", "command": "true", "gpu": 1, "vram_gb": 48}]})
        self.assertIn("cannot run", r["error"])


class DagStatus(unittest.TestCase):
    def test_done_only_when_outputs_exist(self):
        sys.path.insert(0, BIN); import farm_dag
        tmp = tempfile.mkdtemp(); ui.FARM = tmp; os.makedirs(tmp + "/dags"); self.addCleanup(shutil.rmtree, tmp, True)
        out = tmp + "/a.out"
        dag = farm_dag.Dag([{"id": "a", "command": "x", "outputs": [out], "job_id": "J1", "retries": 0}], path=tmp + "/dags/p-1.json"); dag.save()
        ui.STATE["jobs"] = [{"id": "J1", "status": "Completed"}]
        r = ui.dag_status()["pipelines"][0]
        self.assertEqual(r["tasks"][0]["state"], "failed")            # farm says completed but no output file
        dag = farm_dag.Dag([{"id": "a", "command": "x", "outputs": [out], "job_id": "J1"}], path=tmp + "/dags/p-1.json"); dag.save()
        open(out, "w").write("data")
        self.assertTrue(ui.dag_status("p-1")["pipelines"][0]["succeeded"])


class TopsSpread(unittest.TestCase):
    def test_spread_flag_reaches_command(self):
        calls = []; ui.dl = lambda *a: (calls.append(a), "JobID=" + "e" * 24)[1]
        ui.load_meta = lambda: {}; ui.save_meta = lambda m: None; ui.hfs_hosts = lambda: {}
        d = tempfile.mkdtemp(dir=ui.HOME); self.addCleanup(shutil.rmtree, d, True); hip = d + "/s.hipnc"; open(hip, "w").close()
        ui.submit_tops({"scene": hip, "node": "/obj/t/x", "hfs": "hfs22.0.466", "spread": True})
        self.assertIn("--spread", calls[-1][calls[-1].index("-arguments") + 1])


class LockLaunch(unittest.TestCase):
    def test_lock_uses_idempotent_start_not_pgrep(self):
        cmds = []
        orig = ui.subprocess.run; self.addCleanup(setattr, ui.subprocess, "run", orig)
        ui.subprocess.run = lambda c, **k: cmds.append(c)
        tmp = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, tmp, True); ui.LOCKDIR = tmp + "/lock"
        ui.STATE["workers"] = [{"name": "other1", "live": True}]
        ui.lock_machines("other1", "lock")
        text = " ".join(cmds[-1]); self.assertIn("farm-lock start", text); self.assertNotIn("pgrep", text)


class JobsAndTops(unittest.TestCase):
    def _server(self):
        import threading, urllib.request
        from http.server import ThreadingHTTPServer
        srv = ThreadingHTTPServer(("127.0.0.1", 0), ui.H); threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown); self.addCleanup(srv.server_close)
        def post(path, body):
            req = urllib.request.Request(f"http://127.0.0.1:{srv.server_port}{path}", json.dumps(body).encode(), {"Content-Type": "application/json"})
            return json.load(urllib.request.urlopen(req, timeout=10))
        return post

    def test_delete_job_and_clear_completed(self):
        calls = []; ui.dl = lambda *a: (calls.append(a), "")[1]
        post = self._server(); ids = ["a" * 24, "b" * 24, "c" * 24]
        ui.STATE["jobs"] = [{"id": ids[0], "status": "Completed"}, {"id": ids[1], "status": "Rendering"}, {"id": ids[2], "status": "Failed"}]
        self.assertEqual(post("/api/job", {"action": "delete", "ids": [ids[1]]}), {"ok": True})
        self.assertEqual(calls[-1], ("-DeleteJob", ids[1]))
        r = post("/api/job", {"action": "delete_completed"})
        self.assertEqual(r["deleted"], 1); self.assertEqual(calls[-1], ("-DeleteJob", ids[0]))   # never the running or failed ones
        ui.dl = lambda *a: "ERROR: boom"
        self.assertIn("error", post("/api/job", {"action": "delete", "ids": [ids[0]]}))           # failures are reported, not swallowed

    def test_tops_info_is_cached_per_file_version(self):
        n = []; ui._tops_info = lambda h: (n.append(h), {"topnets": []})[1]; ui.TOPS_CACHE.clear()
        d = tempfile.mkdtemp(dir=ui.HOME); self.addCleanup(shutil.rmtree, d, True); hip = d + "/s.hipnc"; open(hip, "w").write("a")
        ui.tops_info(hip); ui.tops_info(hip); self.assertEqual(len(n), 1)
        open(hip, "w").write("changed scene"); ui.tops_info(hip); self.assertEqual(len(n), 2)

    def test_lock_overlay_hardening_present(self):
        src = open(os.path.join(BIN, "farm_lock_qt.py")).read()
        for needle in ("def closeEvent", "X11BypassWindowManagerHint", "grabKeyboard", "self.covers", "setVisible(has_pin())"):
            self.assertIn(needle, src)
        self.assertIn("bin/farm-lock\" start", open(os.path.join(BIN, "farm-heartbeat")).read())


class JobsAndTops(unittest.TestCase):
    def _server(self):
        import threading, urllib.request
        from http.server import ThreadingHTTPServer
        srv = ThreadingHTTPServer(("127.0.0.1", 0), ui.H); threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown); self.addCleanup(srv.server_close)
        def post(path, body):
            req = urllib.request.Request(f"http://127.0.0.1:{srv.server_port}{path}", json.dumps(body).encode(), {"Content-Type": "application/json"})
            return json.load(urllib.request.urlopen(req, timeout=10))
        return post

    def test_delete_job_and_clear_completed(self):
        calls = []; ui.dl = lambda *a: (calls.append(a), "")[1]
        post = self._server(); ids = ["a" * 24, "b" * 24, "c" * 24]
        ui.STATE["jobs"] = [{"id": ids[0], "status": "Completed"}, {"id": ids[1], "status": "Rendering"}, {"id": ids[2], "status": "Failed"}]
        self.assertEqual(post("/api/job", {"action": "delete", "ids": [ids[1]]}), {"ok": True})
        self.assertEqual(calls[-1], ("-DeleteJob", ids[1]))
        r = post("/api/job", {"action": "delete_completed"})
        self.assertEqual(r["deleted"], 1); self.assertEqual(calls[-1], ("-DeleteJob", ids[0]))   # never the running or failed ones
        ui.dl = lambda *a: "ERROR: boom"
        self.assertIn("error", post("/api/job", {"action": "delete", "ids": [ids[0]]}))           # failures are reported, not swallowed

    def test_tops_info_is_cached_per_file_version(self):
        n = []; ui._tops_info = lambda h: (n.append(h), {"topnets": []})[1]; ui.TOPS_CACHE.clear()
        d = tempfile.mkdtemp(dir=ui.HOME); self.addCleanup(shutil.rmtree, d, True); hip = d + "/s.hipnc"; open(hip, "w").write("a")
        ui.tops_info(hip); ui.tops_info(hip); self.assertEqual(len(n), 1)
        open(hip, "w").write("changed scene"); ui.tops_info(hip); self.assertEqual(len(n), 2)

    def test_lock_overlay_hardening_present(self):
        src = open(os.path.join(BIN, "farm_lock_qt.py")).read()
        for needle in ("def closeEvent", "X11BypassWindowManagerHint", "grabKeyboard", "self.covers", "setVisible(has_pin())"):
            self.assertIn(needle, src)
        self.assertIn("bin/farm-lock\" start", open(os.path.join(BIN, "farm-heartbeat")).read())
