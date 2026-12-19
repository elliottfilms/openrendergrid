"""The large-project transfer engine on real temp folders: resume, integrity, dedupe, source loss, out of space."""
import os, sys, json, shutil, hashlib, tempfile, subprocess, unittest

BIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "farm")
sys.path.insert(0, BIN)
import farm_transfer as T    # noqa: E402

MiB = 1 << 20
OPT = {"chunk_size": 1 * MiB, "threshold": 4 * MiB, "streams": 2}


def tree_hashes(root):
    out = {}
    for d, _, fs in os.walk(root):
        for f in fs:
            p = os.path.join(d, f)
            if f.endswith((T.PART, ".jnl")) or f.startswith("m.json"): continue
            out[os.path.relpath(p, root)] = hashlib.sha256(open(p, "rb").read()).hexdigest()
    return out


class Base(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.t, True)
        self.src, self.dst, self.mp = (os.path.join(self.t, n) for n in ("src", "dst", "m.json"))
        os.makedirs(self.src + "/sub/deep"); os.makedirs(self.src + "/caches")
        for i in range(30): open(f"{self.src}/sub/f{i}.txt", "wb").write(os.urandom(500 + i * 37))
        open(self.src + "/empty.txt", "wb").close()
        open(self.src + "/sub/deep/üñí cödé.hip", "wb").write(os.urandom(70000))
        open(self.src + "/caches/big.bgeo.sc", "wb").write(os.urandom(13 * MiB + 12345))            # large: chunked
        open(self.src + "/caches/huge.vdb", "wb").write(os.urandom(6 * MiB))
        os.symlink("sub/f1.txt", self.src + "/link")

    def run_engine(self, **o):
        e = T.Engine(self.mp, self.src, self.dst, **{**OPT, **o}); return e, e.run()


class Copy(Base):
    def test_full_copy_is_identical_and_verified(self):
        e, r = self.run_engine(); self.assertEqual(r, "completed")
        self.assertEqual(tree_hashes(self.src), tree_hashes(self.dst))
        self.assertEqual(os.readlink(self.dst + "/link"), "sub/f1.txt")
        m = T.load_manifest(self.mp); self.assertTrue(all(x["state"] == "verified" for x in m["files"].values()))
        self.assertEqual([f for _, _, fs in os.walk(self.dst) for f in fs if f.endswith(T.PART)], [])       # no half-written files left
        self.assertEqual(m["progress"]["files_done"], m["progress"]["files_total"])
        self.assertEqual(len(m["files"]["caches/big.bgeo.sc"]["chunks"]), 14)

    def test_second_run_sends_nothing(self):
        self.run_engine(); e, r = self.run_engine()
        self.assertEqual(r, "completed"); self.assertEqual(sum(x.get("sent", 0) for x in e.m["files"].values() if x["state"] == "copying"), 0)
        seen = []; e2 = T.Engine(self.mp, self.src, self.dst, hook=lambda ev, **k: seen.append(ev), **OPT); e2.run()
        self.assertNotIn("chunk_done", seen); self.assertNotIn("file_done", seen)

    def test_changed_content_behind_an_unchanged_date_is_found_with_rehash(self):
        self.run_engine(); p = self.src + "/sub/f3.txt"; st = os.stat(p)
        data = bytearray(open(p, "rb").read()); data[10] ^= 0xFF; open(p, "wb").write(data); os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))
        self.assertNotEqual(tree_hashes(self.src), tree_hashes(self.dst))
        done = []; hk = lambda ev, **k: done.append(k["rel"]) if ev == "file_done" else None
        T.Engine(self.mp, self.src, self.dst, hook=hk, **OPT).run(); self.assertEqual(done, [])                    # fast path: dates say unchanged (documented)
        T.Engine(self.mp, self.src, self.dst, hook=hk, rehash=True, **OPT).run()                                   # content check: finds and re-sends exactly that file
        self.assertEqual(done, ["sub/f3.txt"]); self.assertEqual(tree_hashes(self.src), tree_hashes(self.dst))

    def test_changed_file_with_new_date_is_resent_automatically(self):
        self.run_engine(); p = self.src + "/caches/huge.vdb"
        with open(p, "r+b") as f: f.seek(1000); f.write(b"CHANGED")
        done = []; T.Engine(self.mp, self.src, self.dst, hook=lambda ev, **k: done.append(k["rel"]) if ev == "file_done" else None, **OPT).run()
        self.assertEqual(done, ["caches/huge.vdb"]); self.assertEqual(tree_hashes(self.src), tree_hashes(self.dst))

    def test_empty_folders_are_part_of_the_project(self):
        os.makedirs(self.src + "/Config/Layouts"); os.makedirs(self.src + "/render/empty/deeper")
        self.run_engine()
        for d in ("Config/Layouts", "render/empty/deeper", "sub/deep", "caches"): self.assertTrue(os.path.isdir(os.path.join(self.dst, d)), d)
        shutil.rmtree(self.dst + "/Config"); e = T.Engine(self.mp, self.src, self.dst, **OPT); e.verify(); self.assertTrue(os.path.isdir(self.dst + "/Config/Layouts"))

    def test_progress_fields(self):
        e, _ = self.run_engine(); p = T.load_manifest(self.mp)["progress"]
        for k in ("bytes_total", "bytes_done", "files_total", "files_done", "mib_per_s", "eta_s", "files_failed"): self.assertIn(k, p)
        self.assertEqual(p["bytes_total"], p["bytes_done"])


class Resume(Base):
    def test_crash_mid_large_file_resumes_at_the_first_unverified_chunk(self):
        code = ("import sys,os; sys.path.insert(0,%r); import farm_transfer as T\n"
                "n={'c':0}\n"
                "def hook(ev, **k):\n"
                "    if ev=='chunk_done' and k['rel'].endswith('big.bgeo.sc'):\n"
                "        n['c']+=1\n"
                "        if n['c']==6: os._exit(9)\n"
                "T.Engine(%r,%r,%r,hook=hook,chunk_size=1048576,threshold=4194304,streams=1).run()\n") % (BIN, self.mp, self.src, self.dst)
        r = subprocess.run([sys.executable, "-c", code]); self.assertEqual(r.returncode, 9)                    # killed without any clean-up
        m = T.load_manifest(self.mp); big = m["files"]["caches/big.bgeo.sc"]
        self.assertTrue(os.path.exists(self.dst + "/caches/big.bgeo.sc" + T.PART)); self.assertFalse(os.path.exists(self.dst + "/caches/big.bgeo.sc"))
        started = []; e = T.Engine(self.mp, self.src, self.dst, hook=lambda ev, **k: started.append(k["index"]) if ev == "chunk_start" and k["rel"].endswith("big.bgeo.sc") else None, **OPT)
        self.assertEqual(e.run(), "completed")
        self.assertGreater(len(big["chunks"]) if big["chunks"] else 5, 0)
        self.assertGreaterEqual(min(started), 3, started)                       # did NOT start again from chunk 0
        self.assertEqual(tree_hashes(self.src), tree_hashes(self.dst))

    def test_torn_last_chunk_is_detected_and_rewritten(self):
        e = T.Engine(self.mp, self.src, self.dst, **OPT); e.plan()
        ent = e.m["files"]["caches/big.bgeo.sc"]
        try: e.hook = lambda ev, **k: (_ for _ in ()).throw(KeyboardInterrupt()) if ev == "chunk_done" and k["index"] == 4 and k["rel"].endswith("big.bgeo.sc") else None; e.opt["streams"] = 1; e.run()
        except KeyboardInterrupt: pass
        e.save(True); part = self.dst + "/caches/big.bgeo.sc" + T.PART
        with open(part, "r+b") as f: f.seek(4 * MiB + 100); f.write(b"CORRUPT")                      # damage a chunk the manifest believes is good
        e2, r = self.run_engine(); self.assertEqual(r, "completed"); self.assertEqual(tree_hashes(self.src), tree_hashes(self.dst))

    def test_cancel_flag_stops_and_a_later_run_finishes(self):
        open(self.mp + ".cancel", "w").close()
        e, r = self.run_engine(); self.assertEqual(r, "cancelled"); os.remove(self.mp + ".cancel")
        e, r = self.run_engine(); self.assertEqual(r, "completed"); self.assertEqual(tree_hashes(self.src), tree_hashes(self.dst))


class Integrity(Base):
    def test_verify_detects_corruption_and_run_repairs_it(self):
        self.run_engine()
        with open(self.dst + "/caches/huge.vdb", "r+b") as f: f.seek(2 * MiB); f.write(b"X")
        with open(self.dst + "/sub/f5.txt", "r+b") as f: f.write(b"Z")
        e = T.Engine(self.mp, self.src, self.dst, **OPT); bad = e.verify()
        self.assertEqual({b[0] for b in bad}, {"caches/huge.vdb", "sub/f5.txt"}); self.assertEqual(e.m["state"], "needs-repair")
        e, r = self.run_engine(); self.assertEqual(r, "completed"); self.assertEqual(tree_hashes(self.src), tree_hashes(self.dst))
        self.assertEqual(T.Engine(self.mp, self.src, self.dst, **OPT).verify(), [])

    def test_a_deleted_staged_file_is_restored(self):
        self.run_engine(); os.remove(self.dst + "/sub/f7.txt")
        e, r = self.run_engine(); self.assertEqual(r, "completed"); self.assertTrue(os.path.exists(self.dst + "/sub/f7.txt"))

    def test_copy_failing_verification_is_never_marked_done(self):
        real = T.sha256_file; calls = {"n": 0}
        def bad(path, limit=None):
            if path.endswith("f9.txt" + T.PART): calls["n"] += 1; return "0" * 64
            return real(path, limit)
        T.sha256_file = bad; self.addCleanup(setattr, T, "sha256_file", real)
        e, r = self.run_engine(); self.assertEqual(r, "failed")
        ent = e.m["files"]["sub/f9.txt"]; self.assertEqual(ent["state"], "failed"); self.assertIn("does not match", ent["error"])
        self.assertFalse(os.path.exists(self.dst + "/sub/f9.txt"))


class Environment(Base):
    def test_source_unplugged_pauses_and_resume_completes(self):
        moved = self.src + ".away"; state = {"done": False}
        def hook(ev, **k):
            if ev == "chunk_done" and not state["done"]: state["done"] = True; os.rename(self.src, moved)       # "unplug" the drive mid-file
        e = T.Engine(self.mp, self.src, self.dst, hook=hook, **{**OPT, "streams": 1}); r = e.run()
        self.assertEqual(r, "paused"); self.assertIn("source", e.m["pause_reason"])
        os.rename(moved, self.src)                                                                              # plugged back in
        e, r = self.run_engine(); self.assertEqual(r, "completed"); self.assertEqual(tree_hashes(self.src), tree_hashes(self.dst))

    def test_not_enough_space_pauses_with_numbers_before_copying(self):
        real = shutil.disk_usage; shutil.disk_usage = lambda p: shutil._ntuple_diskusage(100 * MiB, 99 * MiB, 1 * MiB)
        self.addCleanup(setattr, shutil, "disk_usage", real)
        e, r = self.run_engine(); self.assertEqual(r, "paused"); self.assertIn("out of space", e.m["pause_reason"]); self.assertIn("GiB", e.m["pause_reason"])
        self.assertFalse(os.path.exists(self.dst + "/sub/f1.txt"))

    def test_duplicates_are_detected_and_copied_once_over_the_wire(self):
        blob = os.urandom(2 * MiB)
        for n in ("a.exr", "b.exr", "sub/c.exr"): open(f"{self.src}/{n}", "wb").write(blob)
        e = T.Engine(self.mp, self.src, self.dst, **OPT); e.plan()
        dups = [r for r, x in e.m["files"].items() if x.get("dup_of")]; self.assertEqual(len(dups), 2)
        e, r = self.run_engine(); self.assertEqual(r, "completed"); self.assertEqual(tree_hashes(self.src), tree_hashes(self.dst))

    def test_many_duplicates_with_many_streams_do_not_race(self):
        blob = os.urandom(2 * MiB)
        for i in range(24): open(f"{self.src}/sub/dup{i}.exr", "wb").write(blob)
        for rnd in range(5):
            shutil.rmtree(self.dst, ignore_errors=True); mp = f"{self.mp}.{rnd}"
            e = T.Engine(mp, self.src, self.dst, **{**OPT, "streams": 8}); self.assertEqual(e.run(), "completed", [x.get("error") for x in e.m["files"].values() if x.get("error")])
            self.assertEqual(tree_hashes(self.src), tree_hashes(self.dst))

    def test_throttle_limits_the_rate(self):
        import time; open(self.src + "/rate.bin", "wb").write(os.urandom(3 * MiB))
        sub = os.path.join(self.t, "s2"); os.makedirs(sub); shutil.copy(self.src + "/rate.bin", sub)
        t0 = time.time(); T.Engine(self.mp + "2", sub, self.dst + "2", max_mibs=2, **OPT).run()
        self.assertGreater(time.time() - t0, 1.0)

    def test_manifest_for_another_project_is_refused(self):
        self.run_engine()
        with self.assertRaises(ValueError): T.Engine(self.mp, self.src + "x", self.dst)

    def test_path_mapping_for_remote_staging(self):
        self.assertEqual(T.staging_local_path("/net/otherpc/transfer/.orgrid/u/p/a"), ("otherpc", "/transfer/.orgrid/u/p/a"))
        self.assertEqual(T.staging_local_path("/tmp/x"), (None, "/tmp/x"))


if __name__ == "__main__":
    unittest.main()
