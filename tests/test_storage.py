"""Storage locations, access probes and the placement decision. Real temp folders; no network."""
import os, sys, tempfile, shutil, unittest

BIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "farm")
sys.path.insert(0, BIN)
import farm_storage as S    # noqa: E402

GiB = 2**30


class Allowed(unittest.TestCase):
    def setUp(self):
        self.t = os.path.realpath(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, self.t, True)
        self.home = os.path.join(self.t, "home"); os.makedirs(self.home)

    def test_read_mode(self):
        a = lambda p: S.allowed_location(p, "read", home=self.home)
        self.assertTrue(a(self.home + "/proj/x.hip")); self.assertTrue(a("/transfer/MyProject")); self.assertTrue(a("/net/pg1/transfer/a"))
        self.assertFalse(a("/etc/passwd")); self.assertFalse(a("/home/someoneelse/x")); self.assertFalse(a("relative/path")); self.assertFalse(a(self.home + "\0x"))
        self.assertFalse(a(self.home + "/../outside"))

    def test_symlink_out_of_home_is_rejected(self):
        os.symlink("/etc", os.path.join(self.home, "link"))
        self.assertFalse(S.allowed_location(self.home + "/link/passwd", "read", home=self.home))

    def test_managed_mode_is_only_the_farms_own_folder(self):
        u = S.user(); m = lambda p, **k: S.allowed_location(p, "managed", home=self.home, **k)
        self.assertTrue(m(f"/transfer/.orgrid/{u}/projects/p1")); self.assertTrue(m(f"/net/pg9/transfer/.orgrid/{u}"))
        self.assertFalse(m("/transfer/SomeoneElsesProject")); self.assertFalse(m("/transfer/.orgrid/otheruser/projects/p1"))
        self.assertFalse(m(f"/transfer/.orgrid/{u}/../../../etc")); self.assertFalse(m("/transfer")); self.assertFalse(m(f"/elsewhere/.orgrid/{u}/p"))
        self.assertTrue(m(os.path.join(self.t, "base", ".orgrid", u, "p"), bases=[os.path.join(self.t, "base")]))


class Probe(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.t, True)

    def test_probe_ok_and_cleans_up(self):
        r = S.probe(self.t, mib=2)
        self.assertTrue(r["ok"], r); self.assertGreater(r["free_bytes"], 0); self.assertGreater(r["write_mibs"], 0)
        root = S.managed_root(self.t); self.assertTrue(os.path.exists(os.path.join(root, S.MARKER)))
        self.assertEqual([f for f in os.listdir(root) if f.startswith(".probe")], [])          # no test file left behind

    def test_missing_or_unwritable_location_fails_with_a_reason(self):
        r = S.probe(os.path.join(self.t, "not-mounted")); self.assertFalse(r["ok"]); self.assertIn("not found", r["error"])
        os.chmod(self.t, 0o500); self.addCleanup(os.chmod, self.t, 0o700)
        if os.geteuid() != 0:
            r = S.probe(self.t); self.assertFalse(r["ok"]); self.assertIn("Permission", r["error"])


def cand(id_, kind="transfer-nfs", free=900 * GiB, mibs=100, workers=None, ok=True, **k):
    return {"id": id_, "kind": kind, "host": id_, "probe": {"ok": ok, "free_bytes": free, "write_mibs": mibs, "read_mibs": mibs, "error": "denied"}, "worker_ok": workers or {}, **k}


class Choose(unittest.TestCase):
    W = ["w1", "w2", "w3"]
    all_ok = {"w1": True, "w2": True, "w3": True}

    def test_prefers_location_every_worker_reaches(self):
        r = S.choose(300 * GiB, [cand("a", workers={"w1": True, "w2": True, "w3": False}, mibs=200), cand("b", workers=self.all_ok, mibs=90)], self.W)
        self.assertEqual(r["chosen"], "b"); self.assertIn("3 of 3", " ".join(r["reasons"]))

    def test_never_picks_a_place_without_room_and_says_why(self):
        r = S.choose(300 * GiB, [cand("small", free=250 * GiB, workers=self.all_ok), cand("big", free=900 * GiB, workers=self.all_ok)], self.W)
        self.assertEqual(r["chosen"], "big"); self.assertIn("not enough free space", [x for x in r["rejected"] if x["id"] == "small"][0]["why"])

    def test_margin_is_applied(self):
        r = S.choose(300 * GiB, [cand("tight", free=310 * GiB, workers=self.all_ok)], self.W)
        self.assertIsNone(r["chosen"])

    def test_external_drive_is_never_a_destination(self):
        r = S.choose(1 * GiB, [cand("ssd", kind="external", source_only=True, workers=self.all_ok)], self.W)
        self.assertIsNone(r["chosen"]); self.assertIn("source", r["rejected"][0]["why"])

    def test_failed_probe_is_excluded(self):
        r = S.choose(1 * GiB, [cand("bad", ok=False, workers=self.all_ok), cand("good", workers=self.all_ok)], self.W)
        self.assertEqual(r["chosen"], "good"); self.assertIn("denied", r["rejected"][0]["why"])

    def test_home_only_for_small_projects_and_never_when_quota_unknown(self):
        h = cand("home", kind="home", workers=self.all_ok)
        quota = (80 * GiB, 100 * GiB)                                     # 20 GiB left
        self.assertIsNone(S.choose(100 * GiB, [h], self.W, quota=quota)["chosen"])
        self.assertEqual(S.choose(2 * GiB, [h], self.W, quota=quota)["chosen"], "home")
        self.assertIsNone(S.choose(1 * GiB, [h], self.W, quota=None)["chosen"])

    def test_unapproved_shared_course_storage_is_excluded(self):
        r = S.choose(1 * GiB, [cand("public", kind="network-share", workers=self.all_ok)], self.W)
        self.assertIsNone(r["chosen"]); self.assertIn("IT approval", r["rejected"][0]["why"])

    def test_larger_than_home_quota_still_chooses_transfer(self):
        q = (87 * GiB, 100 * GiB)
        r = S.choose(300 * GiB, [cand("home", kind="home", workers=self.all_ok), cand("transfer:x", workers=self.all_ok)], self.W, quota=q)
        self.assertEqual(r["chosen"], "transfer:x")


if __name__ == "__main__":
    unittest.main()
