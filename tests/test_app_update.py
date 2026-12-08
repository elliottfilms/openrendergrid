"""The updater against a throw-away local git 'GitHub' (no network, never touches the real ~/.farm)."""
import atexit, json, os, shutil, subprocess, sys, tempfile, unittest

TMP = tempfile.mkdtemp(prefix="orgrid-test-"); atexit.register(shutil.rmtree, TMP, True)
os.environ["HOME"] = TMP                                  # farm_platform derives every path from these, so set them first
os.environ["ORGRID_HOME"] = os.path.join(TMP, ".farm")
BIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "farm")
sys.path.insert(0, BIN)
import farm_platform as P, farm_update as U            # noqa: E402

ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
OK_TEST = "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): self.assertTrue(True)\n"
BAD_TEST = "import unittest\nclass T(unittest.TestCase):\n    def test_bad(self): self.fail('broken release')\n"


def sh(*a, cwd=None):
    return subprocess.run(a, cwd=cwd, env=ENV, capture_output=True, text=True, check=True).stdout.strip()


class Updater(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.remote = os.path.join(TMP, "remote.git"); cls.work = os.path.join(TMP, "work")
        sh("git", "init", "-q", "--bare", "-b", "dev", cls.remote); sh("git", "clone", "-q", cls.remote, cls.work)
        os.environ["ORGRID_REPO"], os.environ["ORGRID_BRANCH"] = cls.remote, "dev"
        U.ui_state = lambda: None; U.busy_jobs = lambda: []; U.restart_ui = lambda: "restart skipped in test"

    def release(self, version, script="echo one", tests=OK_TEST, pyfile="x = 1\n"):
        w = self.work
        for d in ("farm", "dashboard", "tests"): os.makedirs(os.path.join(w, d), exist_ok=True)
        open(os.path.join(w, "farm", "farm-hello"), "w").write(f"#!/bin/bash\n{script}\n")
        open(os.path.join(w, "farm", "farm_mod.py"), "w").write(pyfile)
        open(os.path.join(w, "dashboard", "index.html"), "w").write(f"<h1>{version}</h1>")
        open(os.path.join(w, "tests", "test_t.py"), "w").write(tests)
        open(os.path.join(w, "VERSION"), "w").write(version + "\n")
        sh("git", "add", "-A", cwd=w); sh("git", "commit", "-qm", version, cwd=w); sh("git", "push", "-q", "origin", "HEAD:dev", cwd=w)
        return sh("git", "rev-parse", "HEAD", cwd=w)

    def read(self, rel):
        return open(os.path.join(P.FARM_DIR, rel)).read()

    def test_full_lifecycle(self):
        v1 = self.release("1.0.0")
        r = U.check(); self.assertEqual(r["status"], "unmanaged")                      # never silently overwrite an unlinked install
        with self.assertRaises(U.UpdateError): U.apply()
        U.apply(force=True)                                                             # first install: explicit
        self.assertEqual(self.read("ui/index.html"), "<h1>1.0.0</h1>")
        self.assertTrue(os.access(os.path.join(P.FARM_DIR, "bin", "farm-hello"), os.X_OK))   # scripts stay executable
        self.assertEqual(U.installed()["commit"], v1); self.assertEqual(U.check()["status"], "uptodate")

        v2 = self.release("1.1.0", script="echo two")
        r = U.check(); self.assertEqual((r["status"], r["commits"], r["remote_version"]), ("behind", 1, "1.1.0"))
        U.apply(dry_run=True); self.assertEqual(self.read("ui/index.html"), "<h1>1.0.0</h1>")   # dry run changes nothing
        U.apply()
        self.assertEqual(self.read("ui/index.html"), "<h1>1.1.0</h1>"); self.assertIn("two", self.read("bin/farm-hello"))
        self.assertEqual(U.installed()["commit"], v2); self.assertTrue(U.backups())
        self.assertEqual(U.check()["status"], "uptodate")

        self.release("1.2.0", tests=BAD_TEST)                                           # failing tests: never installed
        with self.assertRaisesRegex(U.UpdateError, "tests failed"): U.apply()
        self.assertEqual(self.read("ui/index.html"), "<h1>1.1.0</h1>")

        self.release("1.3.0", pyfile="def broken(:\n")                                  # syntax error: never installed
        with self.assertRaisesRegex(U.UpdateError, "syntax error"): U.apply(run_tests=False)
        self.assertEqual(self.read("ui/index.html"), "<h1>1.1.0</h1>")

        self.release("1.4.0")                                                           # good again; but jobs are rendering
        U.busy_jobs = lambda: ["city"]
        with self.assertRaisesRegex(U.UpdateError, "jobs are rendering"): U.apply()
        self.assertEqual(self.read("ui/index.html"), "<h1>1.1.0</h1>")
        U.busy_jobs = lambda: []
        U.apply(); self.assertEqual(self.read("ui/index.html"), "<h1>1.4.0</h1>")

        U.rollback(restart=False)                                                       # one command undoes it
        self.assertEqual(self.read("ui/index.html"), "<h1>1.1.0</h1>")

    def test_never_downgrades(self):
        self.release("2.0.0"); U.apply(force=True)
        newer = self.release("2.1.0"); U.apply()
        sh("git", "push", "-q", "-f", "origin", f"{newer}~1:dev", cwd=self.work)         # GitHub moved back to an older commit
        self.assertEqual(U.check()["status"], "ahead")
        U.apply(); self.assertEqual(self.read("ui/index.html"), "<h1>2.1.0</h1>")

    def test_unreachable_repo_is_reported_not_raised(self):
        old = U.config
        U.config = lambda: {**old(), "repo": os.path.join(TMP, "does-not-exist.git")}
        try: r = U.check(save=False)
        finally: U.config = old
        self.assertEqual(r["status"], "error")

    def test_repo_to_install_layout_is_the_inverse_of_sync(self):
        # (built with % so scripts/sync_from_farm.sh's sed does not rewrite this test's own strings)
        tpl = 'BIN = os.path.join(HERE, "..", "%s")\nx = os.path.join(a, "%s")\np = HERE + "/../%s/farm-ui"\n'
        repo_form, installed_form = tpl % (("farm",) * 3), tpl % (("bin",) * 3)
        self.assertEqual(U._tests_to_install_layout(repo_form.encode()), installed_form.encode())

    def test_platform_seams(self):
        self.assertIn(P.NAME, ("linux", "windows", "macos"))
        self.assertTrue(P.deadline_command().endswith(P.exe("deadlinecommand")))
        self.assertEqual(P.script_cmd("/x/farm-up")[0], "/x/farm-up" if not P.IS_WIN else sys.executable)
        self.assertEqual(P.script_cmd("/x/a.py")[0], sys.executable)


if __name__ == "__main__":
    unittest.main()
