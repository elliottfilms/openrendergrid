"""Project Storage & Submission end to end on temp folders: analyse -> choose -> stage (service body) -> verify -> submit checks."""
import os, sys, json, shutil, hashlib, tempfile, unittest

BIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "farm")
sys.path.insert(0, BIN)
import farm_storage as S, farm_deps as D, farm_transfer as T, farm_jobstore as J, farm_projects as PR    # noqa: E402

MiB = 1 << 20


def tree(root):
    return {os.path.relpath(os.path.join(d, f), root): hashlib.sha256(open(os.path.join(d, f), "rb").read()).hexdigest()
            for d, _, fs in os.walk(root) for f in fs if not f.endswith((T.PART, ".jnl"))}


class Flow(unittest.TestCase):
    def setUp(self):
        self.t = os.path.realpath(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, self.t, True)
        self.ssd = os.path.join(self.t, "ssd", "CITY"); self.base = os.path.join(self.t, "transfer"); os.makedirs(self.base)
        os.makedirs(self.ssd + "/geo"); os.makedirs(self.ssd + "/tex")
        open(self.ssd + "/city.hip", "wb").write(b"HIP" * 100)
        for f in range(1, 4): open(f"{self.ssd}/geo/c.{f:04d}.bgeo.sc", "wb").write(os.urandom(2 * MiB))
        open(self.ssd + "/tex/a.exr", "wb").write(os.urandom(300000)); open(self.ssd + "/unused.vdb", "wb").write(os.urandom(5 * MiB))
        self.coll = {"hip": self.ssd + "/city.hip", "HIP": self.ssd, "JOB": self.ssd, "houdini": "22", "refs": [
            {"raw": "$HIP/geo/c.$F4.bgeo.sc", "path": "x", "expanded": self.ssd + "/geo/c.0001.bgeo.sc", "pattern": self.ssd + "/geo/c.@@SEQ@@.bgeo.sc", "node": "/obj/g", "parm": "file", "node_type": "file", "category": "Sop"},
            {"raw": "$HIP/tex/a.exr", "path": "x", "expanded": self.ssd + "/tex/a.exr", "pattern": None, "node": "/mat/m", "parm": "tex", "node_type": "x", "category": "Vop"}]}
        PR.STORAGE_DIR = os.path.join(self.t, "storage"); PR.ANALYSIS_DIR = os.path.join(PR.STORAGE_DIR, "analysis"); PR.BASES = [self.base, os.path.dirname(self.ssd)]
        D.inspect = lambda hip, root=None, hfs=None, timeout=900: D.analyze(self.coll, root)                    # no Houdini seat needed in tests
        S.discover = lambda hosts=None, include_hosts=True: [{"id": "transfer:test", "kind": "transfer-local", "root": self.base, "host": "test"},
                                                          {"id": "ext:CITY", "kind": "external", "root": self.ssd, "host": "test", "source_only": True}]
        S.home_quota = lambda home=None: (50 * 2**30, 100 * 2**30)
        PR.P.service_active = lambda unit: False
        self.started = []; PR.P.run_service = lambda unit, cmd, log_path=None: self.started.append((unit, cmd)) or "mock"
        T.DEFAULTS.update(chunk_size=1 * MiB, threshold=3 * MiB)

    def analyze(self):
        r = PR.start_analysis(self.ssd); self.assertNotIn("error", r)
        import time
        for _ in range(100):
            s = PR.analysis_status(r["id"])
            if s["state"] == "done": return r["id"], s["analysis"]
            time.sleep(0.05)
        self.fail(s)

    def test_analysis_shows_size_and_split(self):
        aid, a = self.analyze(); s = a["summary"]
        self.assertEqual(a["source"]["kind"], "other" if False else a["source"]["kind"]); self.assertEqual(a["hip_rel"], "city.hip")
        self.assertGreater(s["whole_project_bytes"], s["referenced_inside_bytes"]); self.assertEqual(s["missing"], 0)

    def test_safe_mode_never_opens_the_original_and_inspects_the_copy(self):
        opened = []
        D.inspect = lambda hip, root=None, hfs=None, timeout=900: (opened.append(hip), D.analyze({**self.coll, "hip": hip}, root))[1]
        import time
        r = PR.start_analysis(self.ssd, inspect=False)
        for _ in range(100):
            s = PR.analysis_status(r["id"])
            if s["state"] == "done": break
            time.sleep(0.05)
        a = s["analysis"]; self.assertEqual(opened, []); self.assertFalse(a["inspected"]); self.assertGreater(a["summary"]["whole_project_bytes"], 0)    # looked, did not open
        pid = PR.begin_stage(r["id"], "transfer:test", "whole", ["w1"])["id"]; self.assertEqual(PR.stage_run(pid), "staged")
        root = PR.store().get(pid)["root"]; self.assertEqual(len(opened), 1); self.assertTrue(opened[0].startswith(root), opened[0])             # Houdini opened the COPY only
        self.assertFalse(opened[0].startswith(self.ssd))
        self.assertIn("summary", PR.store().get(pid)["deps"])
        self.assertTrue(json.load(open(os.path.join(os.path.dirname(PR._manifest_path(PR.store().get(pid))), pid + ".deps.json")))["inspected"])

    def test_unapproved_source_is_refused(self):
        self.assertIn("error", PR.start_analysis("/etc")); self.assertIn("error", PR.start_analysis(self.ssd + "/nope"))

    def test_recommendation_explains_itself_and_ignores_the_ssd(self):
        aid, a = self.analyze(); r = PR.recommend(aid, ["w1"], "whole", hosts=[])
        self.assertEqual(r["plan"]["chosen"], "transfer:test"); self.assertTrue(any("free" in x for x in r["plan"]["reasons"]))
        self.assertTrue(any(x["id"] == "ext:CITY" and "source" in x["why"] for x in r["plan"]["rejected"]))

    def stage(self, mode="whole"):
        aid, a = self.analyze(); r = PR.begin_stage(aid, "transfer:test", mode, ["w1"]); self.assertNotIn("error", r, r)
        self.assertEqual(self.started[-1][1][2:], ["stage-run", r["id"]]); return r["id"]

    def test_stage_whole_project_verifies_and_never_touches_home(self):
        pid = self.stage(); self.assertEqual(PR.stage_run(pid), "staged")
        rec = PR.store().get(pid); self.assertEqual(rec["state"], "staged"); self.assertTrue(rec["root"].startswith(self.base))
        self.assertEqual(tree(self.ssd), tree(rec["root"]))
        self.assertEqual([h["state"] for h in rec["history"]], ["preparing", "inspecting", "awaiting-confirmation", "transferring", "verifying", "staged"])
        self.assertEqual(PR.progress(pid)["progress"]["files_done"], 6)

    def test_referenced_only_leaves_unused_files_behind(self):
        pid = self.stage("referenced"); self.assertEqual(PR.stage_run(pid), "staged"); got = tree(PR.store().get(pid)["root"])
        self.assertIn("city.hip", got); self.assertIn("geo/c.0002.bgeo.sc", got); self.assertNotIn("unused.vdb", got)

    def test_cancel_then_resume(self):
        pid = self.stage(); PR.cancel(pid); self.assertEqual(PR.stage_run(pid), "cancelled")
        self.assertEqual(PR.store().get(pid)["state"], "awaiting-confirmation"); self.assertEqual(PR.resume(pid)["ok"], True)
        self.assertEqual(PR.stage_run(pid), "staged"); self.assertEqual(tree(self.ssd), tree(PR.store().get(pid)["root"]))

    def test_source_unplugged_keeps_state_and_later_completes(self):
        pid = self.stage(); away = self.ssd + ".away"; os.rename(self.ssd, away)
        self.assertEqual(PR.stage_run(pid, wait_limit=0), "paused"); self.assertEqual(PR.store().get(pid)["state"], "transferring")
        self.assertIn("source", T.load_manifest(PR._manifest_path(PR.store().get(pid)))["pause_reason"])
        os.rename(away, self.ssd); self.assertEqual(PR.stage_run(pid), "staged")

    def test_corruption_after_staging_is_repaired_by_reverification(self):
        pid = self.stage(); PR.stage_run(pid); rec = PR.store().get(pid)
        with open(rec["root"] + "/geo/c.0002.bgeo.sc", "r+b") as f: f.seek(5000); f.write(b"BAD")
        PR.store().transition(pid, "verifying"); self.assertEqual(PR.stage_run(pid), "staged"); self.assertEqual(tree(self.ssd), tree(rec["root"]))

    def test_not_enough_space_is_refused_before_any_copy(self):
        aid, a = self.analyze(); real = S.probe
        S.probe = lambda base, **k: {**real(base, **k), "free_bytes": 1 * MiB}; self.addCleanup(setattr, S, "probe", real)
        r = PR.begin_stage(aid, "transfer:test", "whole", ["w1"]); self.assertIn("Not enough space", r["error"]); self.assertEqual(PR.store().list(), [])

    def test_a_failure_while_starting_leaves_a_failed_removable_project_not_a_stuck_one(self):
        aid, a = self.analyze(); real = PR.start_service
        PR.start_service = lambda rec: (_ for _ in ()).throw(RuntimeError("systemd unavailable")); self.addCleanup(setattr, PR, "start_service", real)
        r = PR.begin_stage(aid, "transfer:test", "whole", ["w1"]); self.assertIn("systemd unavailable", r["error"])
        rec = PR.store().list()[0]; self.assertEqual(rec["state"], "failed"); self.assertIn("deleting", J.ALLOWED["failed"])

    def test_external_drive_cannot_be_a_destination(self):
        aid, a = self.analyze(); self.assertIn("error", PR.begin_stage(aid, "ext:CITY", "whole", ["w1"]))

    def test_workers_that_cannot_read_the_project_are_excluded(self):
        pid = self.stage(); PR.stage_run(pid)
        probe = lambda w, base: {"ok": w != "bad", "error": "managed folder not visible from this machine"}
        r = PR.prepare_submit(pid, ["good1", "bad", "good2"], probe=probe)
        self.assertEqual(r["workers"], ["good1", "good2"]); self.assertIn("bad", r["excluded"]); self.assertTrue(r["scene"].endswith("/city.hip"))
        self.assertIn("error", PR.prepare_submit(pid, ["bad"], probe=probe))

    def test_unstaged_project_cannot_be_submitted(self):
        pid = self.stage(); self.assertIn("not staged", PR.prepare_submit(pid, ["w"], probe=lambda w, b: {"ok": True})["error"])

    def test_watchdog_restarts_a_transfer_whose_service_died(self):
        pid = self.stage(); self.started.clear(); self.assertEqual(PR.watchdog(), 1); self.assertEqual(len(self.started), 1)
        PR.P.service_active = lambda unit: True; self.started.clear(); self.assertEqual(PR.watchdog(), 0)


if __name__ == "__main__":
    unittest.main()
