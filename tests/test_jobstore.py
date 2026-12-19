"""Staged-project records, state machine, leases and the safety rules of cleanup. Real temp folders."""
import os, sys, time, shutil, tempfile, unittest

BIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "farm")
sys.path.insert(0, BIN)
import farm_storage as S, farm_jobstore as J    # noqa: E402


class StoreCase(unittest.TestCase):
    def setUp(self):
        self.t = os.path.realpath(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, self.t, True)
        self.base = os.path.join(self.t, "transfer"); os.makedirs(self.base)
        S.probe(self.base, mib=1)                                                       # creates <base>/.orgrid/<user>/ with its marker
        self.store = J.Store(os.path.join(self.t, "idx"), bases=[self.base], lease_ttl=1)
        self.src = os.path.join(self.t, "ssd"); os.makedirs(self.src); open(self.src + "/shot.hip", "w").write("scene")

    def make(self, name="city", state="staged", **k):
        r = self.store.create(name, {"path": self.src, "kind": "external"}, self.base, size_bytes=1234, **k)
        open(os.path.join(r["root"], "data.bin"), "wb").write(b"x" * 1234)
        for s in ("inspecting", "awaiting-confirmation", "transferring", "verifying", "staged")[: ["inspecting", "awaiting-confirmation", "transferring", "verifying", "staged"].index(state) + 1] if state != "preparing" else ():
            r = self.store.transition(r["id"], s)
        return r


class Lifecycle(StoreCase):
    def test_create_and_list(self):
        r = self.make(state="preparing"); self.assertEqual(self.store.get(r["id"])["state"], "preparing")
        self.assertEqual([x["id"] for x in self.store.list()], [r["id"]]); self.assertTrue(os.path.isdir(r["root"]))

    def test_unapproved_location_is_refused(self):
        with self.assertRaises(J.StoreError): self.store.create("x", {}, "/etc")
        with self.assertRaises(J.StoreError): self.store.create("x", {}, os.path.join(self.t, "not-a-base"))

    def test_valid_path_through_the_whole_lifecycle_and_history(self):
        r = self.make(state="staged")
        for s in ("queued", "rendering", "completed", "awaiting-cleanup", "deleting", "deleted"): r = self.store.transition(r["id"], s)
        self.assertEqual([h["state"] for h in r["history"]][:3], ["preparing", "inspecting", "awaiting-confirmation"]); self.assertEqual(r["state"], "deleted")

    def test_invalid_transitions_are_refused(self):
        r = self.make(state="staged")
        for bad in ("rendering", "completed", "transferring-x", "preparing"):
            with self.assertRaises(J.StoreError): self.store.transition(r["id"], bad)
        self.assertEqual(self.store.get(r["id"])["state"], "staged")

    def test_every_project_state_with_a_verify_button_can_be_verified(self):
        for start in ("staged", "completed", "archived", "failed", "awaiting-cleanup"):
            self.assertIn("verifying", J.ALLOWED[start], start)

    def test_a_failed_project_can_be_resumed_and_resubmitted(self):
        r = self.make(state="transferring"); self.store.transition(r["id"], "failed", "source unplugged")
        self.assertEqual(self.store.transition(r["id"], "transferring")["state"], "transferring")

    def test_records_survive_a_lost_index(self):
        r = self.make(); os.remove(self.store.index_path)
        self.assertEqual(self.store.list(), []); self.store.rebuild_index([self.base]); self.assertEqual(self.store.list()[0]["id"], r["id"])

    def test_unreachable_storage_is_reported_not_crashed(self):
        r = self.make(); os.remove(self.store.rec_path(self.base, r["id"]))
        row = self.store.list()[0]; self.assertEqual(row["state"], "unreachable")

    def test_lock_release_works_even_if_the_filesystem_cannot_remove_the_folder_yet(self):
        r = self.make(); real = os.rmdir
        def flaky(p, *a, **k):
            if ".lock" in str(p): raise OSError(39, "Directory not empty (simulated delayed delete on NTFS)")
            return real(p, *a, **k)
        os.rmdir = flaky; self.addCleanup(setattr, os, "rmdir", real)
        for s in ("queued", "rendering", "completed"): self.store.transition(r["id"], s)                      # every release must still free the lock name
        self.assertEqual(self.store.get(r["id"])["state"], "completed")

    def test_many_rapid_transitions(self):
        r = self.make()
        for _ in range(40): self.store.job_state(r["id"], "j1", "queued")

    def test_stale_lock_from_a_crashed_writer_does_not_block_forever(self):
        r = self.make(); lock = self.store.rec_path(self.base, r["id"]) + ".lock"; os.mkdir(lock); old = time.time() - 3600; os.utime(lock, (old, old))
        self.assertEqual(self.store.transition(r["id"], "queued")["state"], "queued")


class Leases(StoreCase):
    def test_lease_blocks_and_expires(self):
        r = self.make(); r = self.store.transition(r["id"], "archived")
        self.store.lease(self.base, r["id"], "pc1", "jobabcdef12")
        self.assertTrue(any("pc1" in b for b in self.store.blockers(self.store.get(r["id"]))))
        time.sleep(1.2); self.assertEqual(self.store.active_leases(self.base, r["id"]), [])                 # a crashed worker cannot block cleanup forever

    def test_release_removes_the_lease(self):
        r = self.make(); self.store.lease(self.base, r["id"], "pc1", "j1"); self.store.release(self.base, r["id"], "pc1", "j1")
        self.assertEqual(self.store.active_leases(self.base, r["id"]), [])


class Cleanup(StoreCase):
    def ready(self):
        r = self.make(); r = self.store.transition(r["id"], "archived"); self.store.save({**self.store.get(r["id"]), "retain": False}); return self.store.get(r["id"])

    def test_dry_run_deletes_nothing_and_says_what_would_go(self):
        r = self.ready(); p = self.store.delete(r["id"]); self.assertFalse(p["deleted"]); self.assertTrue(p["can_delete"])
        self.assertEqual((p["files"], p["bytes"]), (1, 1234)); self.assertTrue(os.path.exists(r["root"] + "/data.bin"))

    def test_confirmed_delete_removes_only_that_project(self):
        a = self.ready(); b = self.make("other"); open(os.path.join(os.path.dirname(a["root"]), "..", "keep.txt"), "w").write("k")
        other_user = os.path.join(self.base, ".orgrid", "someone-else"); os.makedirs(other_user); open(other_user + "/theirs.bin", "w").write("t")
        top = os.path.join(self.base, "Student Project"); os.makedirs(top); open(top + "/precious.hip", "w").write("p")
        r = self.store.delete(a["id"], confirm=True)
        self.assertTrue(r["deleted"]); self.assertFalse(os.path.exists(a["root"])); self.assertEqual(self.store.get(a["id"])["state"], "deleted")
        for must_survive in (b["root"] + "/data.bin", other_user + "/theirs.bin", top + "/precious.hip", self.src + "/shot.hip", os.path.join(self.base, ".orgrid", S.user(), "keep.txt")):
            self.assertTrue(os.path.exists(must_survive), must_survive)

    def test_never_while_rendering_or_leased_or_job_active(self):
        r = self.ready(); self.store.lease(self.base, r["id"], "pc9", "jobzzzzzzzz")
        with self.assertRaisesRegex(J.StoreError, "pc9"): self.store.delete(r["id"], confirm=True)
        self.store.release(self.base, r["id"], "pc9", "jobzzzzzzzz"); self.store.attach_job(r["id"], "job11111111")
        with self.assertRaisesRegex(J.StoreError, "job11111"): self.store.delete(r["id"], confirm=True)
        self.store.job_state(r["id"], "job11111111", "Completed"); self.assertTrue(self.store.delete(r["id"], confirm=True)["deleted"])

    def test_retained_projects_need_explicit_override(self):
        r = self.make(); r = self.store.transition(r["id"], "archived")                                       # retain defaults to True
        with self.assertRaisesRegex(J.StoreError, "retain"): self.store.delete(r["id"], confirm=True)
        self.assertTrue(self.store.delete(r["id"], confirm=True, override_retain=True)["deleted"])

    def test_failure_or_logout_never_deletes(self):
        r = self.make(); self.store.transition(r["id"], "queued"); self.store.transition(r["id"], "failed", "worker crashed")
        self.assertTrue(os.path.exists(r["root"] + "/data.bin")); self.assertEqual(self.store.get(r["id"])["state"], "failed")

    def test_symlinked_project_folder_is_refused(self):
        r = self.ready(); victim = os.path.join(self.t, "victim"); os.makedirs(victim); open(victim + "/important", "w").write("!")
        shutil.rmtree(r["root"]); os.symlink(victim, r["root"])
        with self.assertRaisesRegex(J.StoreError, "symbolic link|resolves|outside"): self.store.delete(r["id"], confirm=True)
        self.assertTrue(os.path.exists(victim + "/important"))

    def test_a_tampered_record_pointing_elsewhere_is_refused(self):
        r = self.ready(); victim = os.path.join(self.t, "home-stuff"); os.makedirs(victim); open(victim + "/thesis.doc", "w").write("!")
        rec = self.store.get(r["id"]); rec["root"] = victim; self.store.save(rec)
        with self.assertRaisesRegex(J.StoreError, "refusing"): self.store.delete(r["id"], confirm=True)
        self.assertTrue(os.path.exists(victim + "/thesis.doc"))

    def test_missing_marker_refuses(self):
        r = self.ready(); os.remove(os.path.join(S.managed_root(self.base), S.MARKER))
        with self.assertRaisesRegex(J.StoreError, "marker"): self.store.delete(r["id"], confirm=True)

    def test_source_inside_the_folder_is_never_deleted(self):
        r = self.ready(); rec = self.store.get(r["id"]); rec["source"] = {"path": r["root"] + "/sub"}; self.store.save(rec)
        os.makedirs(r["root"] + "/sub")
        with self.assertRaisesRegex(J.StoreError, "source"): self.store.delete(r["id"], confirm=True)

    def test_usage_report(self):
        self.make(); self.make("b"); u = self.store.usage(); self.assertEqual(len(u["projects"]), 2); self.assertEqual(u["total_bytes"], 2468)


class HoldLease(StoreCase):
    def test_scene_in_managed_storage_holds_and_releases_a_lease(self):
        r = self.make(); scene = os.path.join(r["root"], "shot.hip"); open(scene, "w").write("s")
        done = J.hold_lease(scene, interval=0.2)
        self.assertIsNotNone(done); self.assertEqual(len(self.store.active_leases(self.base, r["id"])), 1)
        self.assertTrue(any("using it" in b for b in self.store.blockers(self.store.get(r["id"]))))
        done(); self.assertEqual(self.store.active_leases(self.base, r["id"]), [])

    def test_release_leaves_no_lease_behind_even_with_a_fast_heartbeat(self):
        r = self.make(); scene = os.path.join(r["root"], "shot.hip"); open(scene, "w").write("s")
        for _ in range(15):
            done = J.hold_lease(scene, interval=0.001); time.sleep(0.01); done()
            self.assertEqual(self.store.active_leases(self.base, r["id"]), [])

    def test_scene_elsewhere_holds_nothing(self):
        self.assertIsNone(J.hold_lease(self.src + "/shot.hip"))


if __name__ == "__main__":
    unittest.main()
