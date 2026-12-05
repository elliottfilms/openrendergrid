"""Runs farm-render-rop under hython on a tiny generated scene. Skipped when Houdini is not installed."""
import glob, os, shutil, subprocess, sys, tempfile, unittest

BIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "farm")
HFS = sorted(glob.glob("/opt/hfs*"))[-1:] or [None]
HFS = HFS[0]


def hy(code_or_args, env=None, timeout=240):
    cmd = f"cd {HFS} && source ./houdini_setup_bash >/dev/null 2>&1 && {code_or_args}"
    return subprocess.run(["bash", "-c", cmd], capture_output=True, text=True, timeout=timeout, env=env)


@unittest.skipUnless(HFS and shutil.which("bash"), "needs Houdini under /opt/hfs*")
class RenderRopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.mkdtemp(dir="/var/tmp")
        cls.hip = os.path.join(cls.d, "t.hipnc")
        script = os.path.join(cls.d, "make_scene.py")
        with open(script, "w") as fh:
            fh.write("import hou\n"
                     "g = hou.node('/obj').createNode('geo', 'g'); g.createNode('box')\n"
                     "r = hou.node('/out').createNode('geometry', 'export1'); r.parm('soppath').set('/obj/g/box1')\n"
                     f"r.parm('sopoutput').set('{cls.d}/out/box.$F4.bgeo.sc')\n"
                     f"hou.hipFile.save('{cls.hip}')\n")
        r = hy(f"hython {script}")
        assert os.path.exists(cls.hip), r.stderr[-300:]

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.d, ignore_errors=True)

    def run_rop(self, env_extra=None):
        env = dict(os.environ, **(env_extra or {}))
        return hy(f"hython {BIN}/farm-render-rop {self.hip} /out/export1 sopoutput '' 1 3 1", env=env)

    def test_renders_and_validates(self):
        r = self.run_rop()
        self.assertEqual(r.returncode, 0, r.stdout[-400:] + r.stderr[-400:])
        self.assertIn("validated 3 frame", r.stdout)
        self.assertEqual(len(glob.glob(f"{self.d}/out/box.*.bgeo.sc")), 3)

    def test_invalid_frame_fails_with_exit_4(self):
        r = self.run_rop({"FARM_MIN_BYTES": "999999999"})
        self.assertEqual(r.returncode, 4, r.stdout[-400:])
        self.assertIn("FRAME VALIDATION FAILED", r.stdout)


if __name__ == "__main__":
    unittest.main()
