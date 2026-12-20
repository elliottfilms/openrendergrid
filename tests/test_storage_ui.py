"""The dashboard backend with staged storage: allowed places, worker restriction, job tracking, endpoints. Deadline is mocked."""
import importlib.machinery, importlib.util, os, sys, json, shutil, tempfile, unittest

BIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "farm")
sys.path.insert(0, BIN)
loader = importlib.machinery.SourceFileLoader("farm_ui_storage", os.path.join(BIN, "farm-ui"))
ui = importlib.util.module_from_spec(importlib.util.spec_from_loader("farm_ui_storage", loader)); loader.exec_module(ui)
import farm_storage as S, farm_jobstore as J, farm_projects as PR    # noqa: E402


class Allowed(unittest.TestCase):
    def test_places(self):
        self.assertTrue(ui.allowed_path(os.path.expanduser("~/x.hip"))); self.assertTrue(ui.allowed_path("/transfer/anything"))
        self.assertTrue(ui.allowed_path("/net/pg1/transfer/a")); self.assertFalse(ui.allowed_path("/etc/passwd")); self.assertFalse(ui.allowed_path("/home/other/x.hip"))
        self.assertFalse(ui.allowed_path("relative.hip"))

    def test_existing_home_rule_still_rejects_links_out_of_home(self):
        t = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, t, True); link = os.path.join(os.path.expanduser("~"), ".orgrid-test-link")
        os.symlink("/etc", link); self.addCleanup(os.remove, link)
        self.assertFalse(ui.allowed_path(link + "/passwd"))


class Gate(unittest.TestCase):
    def setUp(self):
        self.t = os.path.realpath(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, self.t, True)
        self.base = os.path.join(self.t, "transfer"); os.makedirs(self.base); S.probe(self.base, mib=1)
        PR.STORAGE_DIR = os.path.join(self.t, "storage"); PR.BASES = [self.base]
        self.st = PR.store(); self.rec = self.st.create("city", {"path": "/ssd/city", "kind": "external"}, self.base, hip="city.hip")
        for s in ("inspecting", "awaiting-confirmation", "transferring", "verifying", "staged"): self.st.transition(self.rec["id"], s)
        self.scene = os.path.join(self.rec["root"], "city.hip"); open(self.scene, "w").write("s")
        ui.STATE["workers"] = [{"name": n, "live": True} for n in ("pcA", "pcB", "pcC")]
        self.calls = []; ui.dl = lambda *a, **k: (self.calls.append(a), "JobID=" + "c" * 24)[1]
        ui.hfs_hosts = lambda: {"hfs22.0.466": ["pcA", "pcB", "pcC"]}
        self._pw = S.probe_worker; self.addCleanup(setattr, S, "probe_worker", self._pw); self._ps, self._pb = PR.STORAGE_DIR, PR.BASES
        S.probe_worker = lambda w, base, timeout=40: {"ok": w != "pcB", "error": "managed folder not visible from this machine"}
        self._conf = S.conf; self.addCleanup(setattr, S, "conf", self._conf); S.conf = lambda: {**S.DEFAULT_CONF, "output_host": "staging"}      # tests never touch the real master drive
        ui.under_home = lambda p: p.startswith(self.t) or os.path.realpath(p).startswith(self.t)         # the temp tree stands in for "an approved place"

    def test_gate_restricts_workers_and_job_is_attached(self):
        self.assertIsNone(ui.storage_gate(self.scene)); self.assertEqual(sorted(ui._SG.ctx["workers"]), ["pcA", "pcC"]); self.assertIn("pcB", ui._SG.ctx["excluded"])
        wl = ui._wl(["pcA", "pcB", "pcC"], ["pcA", "pcB", "pcC"]); self.assertEqual(wl, ["-prop", "Whitelist=pcA,pcC"])
        ui.storage_attach("c" * 24); rec = self.st.get(self.rec["id"]); self.assertIn("c" * 24, rec["jobs"]); self.assertEqual(rec["state"], "queued")

    def test_scene_outside_staged_storage_is_untouched_behaviour(self):
        self.assertIsNone(ui.storage_gate(os.path.join(self.t, "plain.hip"))); self.assertIsNone(ui._SG.ctx)
        self.assertEqual(ui._wl(["pcA"], ["pcA", "pcB"]), ["-prop", "Whitelist=pcA"])                  # old rule: only machines with this Houdini
        self.assertEqual(ui._wl(["pcA", "pcB"], ["pcA", "pcB"]), [])

    def test_nobody_can_read_means_no_job(self):
        S.probe_worker = lambda w, base, timeout=40: {"ok": False, "error": "unreachable"}
        r = ui.storage_gate(self.scene); self.assertIn("No worker can read", r["error"]); self.assertEqual(self.calls, [])

    def test_endpoints(self):
        r = ui.storage_get("projects", {}); self.assertEqual(r["projects"][0]["id"], self.rec["id"]); self.assertEqual(r["usage"]["total_bytes"], 0)
        self.assertEqual(ui.storage_post("project", {"id": self.rec["id"], "action": "retain", "value": False}), {"ok": True})
        self.assertFalse(self.st.get(self.rec["id"])["retain"])
        plan = ui.storage_get("delete-plan", {"id": self.rec["id"]}); self.assertTrue(plan["can_delete"])
        self.assertEqual(ui.storage_post("project", {"id": self.rec["id"], "action": "delete"})["deleted"], False)                # no confirm: nothing deleted
        self.assertTrue(os.path.isdir(self.rec["root"]))
        self.assertIn("error", ui.storage_post("analyze", {"source": "/etc"})); self.assertIn("error", ui.storage_get("nope", {}))
        self.assertTrue(ui.storage_post("project", {"id": self.rec["id"], "action": "delete", "confirm": True})["deleted"]); self.assertFalse(os.path.isdir(self.rec["root"]))

    def test_a_deleted_job_does_not_keep_the_project_locked(self):
        ui.storage_gate(self.scene); ui.storage_attach("d" * 24); self.assertTrue(self.st.blockers(self.st.get(self.rec["id"])))
        PR.sync_jobs([], self.st, lookup=lambda jid: None)                                         # Deadline no longer knows the job
        rec = self.st.get(self.rec["id"]); self.assertEqual(rec["jobs"]["d" * 24]["state"], "gone"); self.assertEqual(rec["state"], "staged"); self.assertEqual(self.st.blockers(rec), [])
        ui.storage_gate(self.scene); ui.storage_attach("e" * 24)                                    # a job that Deadline still has stays a blocker
        PR.sync_jobs([], self.st, lookup=lambda jid: "Rendering"); self.assertEqual(self.st.get(self.rec["id"])["state"], "rendering")

    def test_staged_copy_overrides_are_applied_automatically_unless_switched_off(self):
        real = PR.overrides_for_scene; self.addCleanup(setattr, PR, "overrides_for_scene", real)
        PR.overrides_for_scene = lambda scene, st=None: {"overrides": [{"node": "/stage/m/tex", "parm": "file", "value": "$HIP/tex/a.png", "from": "/ssd/tex/a.png"}]}
        ui.storage_gate(self.scene); self.assertEqual(ui._SG.ctx["overrides"][0]["value"], "$HIP/tex/a.png")
        auto = ui._SG.ctx["overrides"]; self.assertEqual(ui.remap_file(auto) is not None, True)

    def test_a_transfer_path_means_the_master_machines_disk_not_each_workers_own(self):
        self.addCleanup(setattr, ui, "ME", ui.ME); ui.ME = "masterpc"
        self.assertEqual(ui.shared_path("/transfer/Render"), "/net/masterpc/transfer/Render"); self.assertEqual(ui.shared_path("/transfer"), "/net/masterpc/transfer")
        for same in ("/net/other/transfer/x", "/transferx/y", "/home/u/render", "/tmp/transfer/x"): self.assertEqual(ui.shared_path(same), same)

    def test_submit_rewrites_a_transfer_output_folder_and_accepts_an_explicit_frame_list(self):
        for n in ("ME", "allowed_path"): self.addCleanup(setattr, ui, n, getattr(ui, n))
        ui.ME = "masterpc"; made = []; real = os.makedirs; os.makedirs = lambda p, *a, **k: made.append(p); self.addCleanup(setattr, os, "makedirs", real)
        ui.allowed_path = lambda p: True; ui.STATE["workers"] = [{"name": "pcA", "live": True}]
        scene = os.path.join(self.t, "plain.hip"); open(scene, "w").write("s")
        import farm_guard; farm_guard._cache.clear(); real_d = farm_guard.dead_display_machines; self.addCleanup(setattr, farm_guard, "dead_display_machines", real_d)
        farm_guard.dead_display_machines = lambda hosts, **k: ["pcDead"]; ui.STATE["workers"] = [{"name": "pcA", "live": True}, {"name": "pcDead", "live": True}]
        r = ui.submit({"scene": scene, "rop": "/stage/r", "f1": 315, "f2": 2630, "frames": "315-320,400,410-412", "parm": "outputimage", "raw": "$HIP/x", "outDir": "/transfer/Render",
                       "nameTpl": "Return 2.$F4.exr", "hasFrame": True, "hfs": "hfs22.0.466"})
        self.assertNotIn("error", r, r); self.assertIn("/net/masterpc/transfer/Render", r["note"]); self.assertEqual(r["output"], "/net/masterpc/transfer/Render")
        cmd = " ".join(self.calls[-1]); self.assertIn("/net/masterpc/transfer/Render/Return 2.$F4.exr", cmd); self.assertNotIn("'/transfer/Render", cmd); self.assertIn("315-320,400,410-412", cmd); self.assertIn("Left out 1 machine", r["note"]); self.assertIn("Whitelist=pcA", cmd); self.assertNotIn("pcDead", cmd.split("Whitelist=")[1].split()[0]); self.assertIn("FailureDetectionJobErrors=0", cmd); self.assertIn("FailureDetectionTaskErrors=25", cmd)   # one broken machine cannot fail the job
        self.assertEqual(made, ["/net/masterpc/transfer/Render"])
        self.assertIn("error", ui.submit({"scene": scene, "rop": "/stage/r", "f1": 1, "f2": 2, "frames": "1-5;rm -rf", "hfs": "hfs22.0.466"}))

    def test_per_render_overrides_are_validated_and_written_for_the_workers(self):
        path = ui.remap_file([{"node": "/stage/m/tex", "parm": "file", "value": "$HIP/tex/a.png"}])
        self.assertTrue(os.path.isfile(path)); self.addCleanup(os.remove, path); self.assertEqual(json.load(open(path))[0]["parm"], "file")
        self.assertIsNone(ui.remap_file(None)); self.assertIn("error", ui.remap_file([{"node": "bad", "parm": "p", "value": "v"}]))

    def test_job_states_flow_back_to_the_project(self):
        ui.storage_gate(self.scene); ui.storage_attach("c" * 24)
        PR.sync_jobs([{"id": "c" * 24, "status": "Rendering"}], self.st); self.assertEqual(self.st.get(self.rec["id"])["state"], "rendering")
        PR.sync_jobs([{"id": "c" * 24, "status": "Completed"}], self.st); self.assertEqual(self.st.get(self.rec["id"])["state"], "completed")
        self.assertEqual(self.st.get(self.rec["id"])["jobs"]["c" * 24]["state"], "completed")


if __name__ == "__main__":
    unittest.main()
