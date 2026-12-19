"""Dependency classification and packaging, from references a Houdini scene reports (no Houdini needed)."""
import os, sys, tempfile, shutil, unittest

BIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "farm")
sys.path.insert(0, BIN)
import farm_deps as D    # noqa: E402


def ref(raw, expanded=None, parm="file", node="/obj/geo1/file1", pattern=None):
    return {"raw": raw, "path": raw, "expanded": expanded if expanded is not None else raw, "pattern": pattern, "node": node, "parm": parm, "node_type": "file", "category": "Sop"}


class Deps(unittest.TestCase):
    def setUp(self):
        self.t = os.path.realpath(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, self.t, True)
        self.root = os.path.join(self.t, "proj"); os.makedirs(self.root + "/geo"); os.makedirs(self.root + "/tex"); os.makedirs(self.t + "/elsewhere")
        self.hip = self.root + "/shot.hip"; open(self.hip, "wb").write(b"x" * 100)
        for f in range(1, 6): open(f"{self.root}/geo/cache.{f:04d}.bgeo.sc", "wb").write(b"g" * 1000)
        open(self.root + "/tex/wood_1001.exr", "wb").write(b"t" * 500); open(self.root + "/tex/wood_1002.exr", "wb").write(b"t" * 500)
        open(self.root + "/unused_old_sim.vdb", "wb").write(b"u" * 9000)
        open(self.t + "/elsewhere/hdri.exr", "wb").write(b"h" * 4000)
        self.coll = {"hip": self.hip, "HIP": self.root, "JOB": self.root, "houdini": "22.0", "refs": [
            ref("$HIP/geo/cache.$F4.bgeo.sc", self.root + "/geo/cache.0001.bgeo.sc", pattern=self.root + "/geo/cache.@@SEQ@@.bgeo.sc"),   # frame sequence (as hython reports it)
            ref("$HIP/tex/wood_<UDIM>.exr", self.root + "/tex/wood_<UDIM>.exr", pattern=self.root + "/tex/wood_@@UDIM@@.exr"),           # UDIM set
            ref(self.t + "/elsewhere/hdri.exr"),                                                           # outside the project
            ref("$HIP/tex/lost.png", self.root + "/tex/lost.png"),                                         # missing
            ref("$HIP/geo/`chs('x')`.bgeo", "`chs('x')`.bgeo"),                                            # expression
            ref("$HIP/render/out.$F4.exr", self.root + "/render/out.0001.exr", parm="vm_picture", node="/out/mantra1"),   # a render output
            ref("/opt/hfs22.0.466/houdini/otls/x.hda"),                                                    # system file
            ref("op:/obj/geo1/foo"), ref("$HIP/geo/cache.$F4.bgeo.sc", self.root + "/geo/cache.0001.bgeo.sc", pattern=self.root + "/geo/cache.@@SEQ@@.bgeo.sc")]}      # virtual + duplicate

    def test_classification(self):
        a = D.analyze(self.coll, self.root); k = {i["kind"] for i in a["items"]}
        self.assertEqual(k, {"inside", "outside", "missing", "unresolved", "output", "system", "virtual"})
        s = a["summary"]; self.assertEqual(s["references"], 8)                                              # duplicate collapsed
        seq = [i for i in a["items"] if "cache" in i["raw"]][0]; self.assertEqual((seq["files"], seq["bytes"]), (5, 5000))
        udim = [i for i in a["items"] if "UDIM" in i["raw"]][0]; self.assertEqual((udim["files"], udim["bytes"]), (2, 1000))
        self.assertEqual(s["outside_bytes"], 4000); self.assertEqual(s["missing"], 1); self.assertEqual(s["unresolved"], 1)

    def test_nothing_silently_omitted(self):
        nd = D.analyze(self.coll, self.root)["needs_decision"]
        self.assertEqual({n["kind"] for n in nd}, {"missing", "outside", "unresolved"})
        self.assertTrue(all(n["why"] for n in nd))
        self.assertIn("same path", [n for n in nd if n["kind"] == "outside"][0]["why"])

    def test_dependency_size_vs_whole_project(self):
        s = D.analyze(self.coll, self.root)["summary"]
        self.assertEqual(s["referenced_inside_bytes"], 100 + 5000 + 1000)                                  # scene + sequence + udim set
        self.assertEqual(s["whole_project_bytes"], 100 + 5000 + 1000 + 9000)                                # includes the unused 9 KB cache
        self.assertGreater(s["whole_project_bytes"], s["referenced_inside_bytes"])

    def test_package_modes(self):
        a = D.analyze(self.coll, self.root)
        self.assertIsNone(D.package_files(a, "whole")["files"])
        f = D.package_files(a, "referenced")["files"]
        self.assertIn("shot.hip", f); self.assertIn("geo/cache.0003.bgeo.sc", f); self.assertIn("tex/wood_1002.exr", f)
        self.assertNotIn("unused_old_sim.vdb", f)

    def test_the_scene_file_is_never_touched(self):
        before = open(self.hip, "rb").read(); D.analyze(self.coll, self.root); D.package_files(D.analyze(self.coll, self.root), "referenced")
        self.assertEqual(open(self.hip, "rb").read(), before)

    def test_relative_references_resolve_against_the_scene_folder(self):
        c = D.classify(ref("tex/wood_1001.exr", "tex/wood_1001.exr"), self.root, self.root)
        self.assertEqual((c["kind"], c["resolved"]), ("inside", self.root + "/tex/wood_1001.exr"))

    def test_reference_to_the_project_folder_or_a_parent_is_context_not_a_dependency(self):
        for p in (self.root, self.t, os.path.dirname(self.hip)):
            c = D.classify(ref("$JOB", p, parm="path"), self.root, self.root); self.assertEqual((c["kind"], c["bytes"]), ("context", 0), p)

    def test_huge_folder_scan_is_capped_and_flagged(self):
        big = os.path.join(self.t, "bigdir"); os.makedirs(big)
        for i in range(300): open(f"{big}/f{i}", "w").write("x")
        ok, n, size, trunc = D._measure(big, budget=0); self.assertTrue(trunc); self.assertTrue(ok)

    def test_link_pointing_out_of_the_project_counts_as_outside(self):
        os.symlink(self.t + "/elsewhere/hdri.exr", self.root + "/tex/sky.exr")
        c = D.classify(ref("$HIP/tex/sky.exr", self.root + "/tex/sky.exr"), self.root, self.root); self.assertEqual(c["kind"], "outside")


if __name__ == "__main__":
    unittest.main()
