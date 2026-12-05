import os, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "farm"))
import farm_dag as D


def pipeline(d):
    p = lambda n: os.path.join(d, n)
    return [dict(id="sim", command="x", outputs=[p("sim.bgeo")], vram_gb=0),
            dict(id="mesh", command="x", deps=["sim"], inputs=[p("sim.bgeo")], outputs=[p("mesh.bgeo")]),
            dict(id="ww", command="x", deps=["sim"], inputs=[p("sim.bgeo")], outputs=[p("ww.bgeo")]),
            dict(id="final", command="x", deps=["mesh", "ww"], outputs=[p("final.bgeo")])]


class T(unittest.TestCase):
    def test_cycle_and_unknown(self):
        with self.assertRaises(D.DagError): D.Dag([dict(id="a", command="x", deps=["b"]), dict(id="b", command="x", deps=["a"])])
        with self.assertRaises(D.DagError): D.Dag([dict(id="a", command="x", deps=["zz"])])
        with self.assertRaises(D.DagError): D.Dag([dict(id="a b", command="x")])

    def test_runs_in_dependency_order(self):
        with tempfile.TemporaryDirectory() as d:
            g = D.Dag(pipeline(d)); self.assertEqual([t.id for t in g.ready()], ["sim"])
            open(os.path.join(d, "sim.bgeo"), "w").write("data"); g.mark("sim", "done")
            self.assertEqual(sorted(t.id for t in g.ready()), ["mesh", "ww"])      # parallel branches
            self.assertEqual(g.levels()["final"], 2)

    def test_done_requires_outputs_and_retries(self):
        with tempfile.TemporaryDirectory() as d:
            g = D.Dag(pipeline(d)); g.tasks["sim"].retries = 1
            self.assertEqual(g.mark("sim", "done"), "pending")      # output missing -> failure -> retry
            self.assertEqual(g.mark("sim", "done"), "failed")       # retries used up
            self.assertEqual(g.tasks["final"].state, "blocked")
            self.assertTrue(g.finished()); self.assertFalse(g.succeeded())

    def test_reuse_and_recover(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "dag.json"); g = D.Dag(pipeline(d), path=path)
            for i in ("sim", "mesh", "ww", "final"):
                open(os.path.join(d, i + ".bgeo"), "w").write("x"); g.mark(i, "done")
            self.assertTrue(g.succeeded())
            g2 = D.Dag.load(path); self.assertTrue(g2.succeeded())
            for t in g2.tasks.values(): t.state = "pending"
            self.assertEqual(g2.reuse_completed(), 4)               # nothing changed -> nothing repeated
            g3 = D.Dag.load(path)
            for t in g3.tasks.values(): t.state = "pending"
            open(os.path.join(d, "sim.bgeo"), "w").write("changed-input-bigger")   # an input changed
            self.assertLess(g3.reuse_completed(), 4)

    def test_recover_after_crash(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "dag.json"); g = D.Dag(pipeline(d), path=path)
            g.tasks["sim"].state = "running"; g.save()
            g2 = D.Dag.load(path); g2.recover(); self.assertEqual(g2.tasks["sim"].state, "pending")

    def test_vram_placement(self):
        t = D.Task(dict(id="a", command="x", gpu=1, vram_gb=24, software="hfs22.0.466"))
        ok, why = D.Dag.fits(t, {"cores": 8, "gpu": 1, "vram_gb": 8, "software": ["hfs22.0.466"]}); self.assertFalse(ok); self.assertIn("VRAM", why)
        self.assertTrue(D.Dag.fits(t, {"cores": 8, "gpu": 1, "vram_gb": 24, "software": ["hfs22.0.466"]})[0])

    def test_submit_order(self):
        with tempfile.TemporaryDirectory() as d:
            g = D.Dag(pipeline(d)); seen = []
            def sub(t, deps): seen.append((t.id, tuple(deps))); return "J" + t.id
            D.submit_to_deadline(g, sub)
            self.assertEqual(seen[0], ("sim", ())); self.assertEqual(dict(seen)["final"], ("Jmesh", "Jww"))


if __name__ == "__main__":
    unittest.main()
