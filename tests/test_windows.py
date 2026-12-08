"""Windows bring-up logic, run on any OS with the processes mocked (the real thing has not been run on Windows yet)."""
import os, sys, tempfile, unittest

BIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "farm")
sys.path.insert(0, BIN)
import farm_platform as P, farm_win as W    # noqa: E402


class FakeProc:
    def __init__(self, pid): self.pid, self.returncode, self._dead = pid, None, False
    def poll(self): return self.returncode
    def die(self, code=1): self.returncode = code


class Win(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(); self.addCleanup(__import__("shutil").rmtree, self.tmp, True)
        W.RUN, W.LOGS = os.path.join(self.tmp, "run"), os.path.join(self.tmp, "logs"); W.SUPERVISOR_PID = os.path.join(W.RUN, "supervisor.pid")
        W.CONF = os.path.join(self.tmp, "windows.json")

    def test_default_layout_mirrors_the_linux_farm(self):
        c = W.config()
        self.assertTrue(c["mongod"].endswith(os.path.join("mongo", "bin", "mongod.exe")))
        self.assertTrue(c["client"].endswith("Deadline10")); self.assertTrue(c["repository"].endswith("DeadlineRepository10"))
        self.assertEqual(c["dbport"], 27017)

    def test_config_file_overrides_root(self):
        open(W.CONF, "w").write('{"root": "E:\\\\farm"}')
        self.assertTrue(W.config()["mongod"].startswith("E:"))

    def test_worker_environment_keeps_data_under_the_client_folder(self):
        c = W.config(); e = W.deadline_env(c)
        for k in ("DEADLINE_CONFIG_FILE", "DEADLINE_LOG_PATH", "DEADLINE_LOCAL_USER_PATH", "DEADLINE_SYSTEM_PATH", "DEADLINE_ROAMING_USER_PATH"):
            self.assertTrue(e[k].startswith(c["client"]), k)

    def test_prerequisites_report_what_is_missing(self):
        c = {**W.config(), "mongod": os.path.join(self.tmp, "none.exe"), "client": self.tmp, "repository": self.tmp}
        r = W.prerequisites(c)
        self.assertFalse(r["mongod.exe"]); self.assertFalse(r["deadlineworker.exe"]); self.assertFalse(r["repository"])

    def test_supervisor_starts_everything_in_order_and_restarts_what_dies(self):
        started, procs = [], {}
        def mk(name):
            def fn(c):
                p = FakeProc(100 + len(started)); started.append(name); procs[name] = p; return p
            return fn
        svc = (("mongod", mk("mongod")), ("worker", mk("worker")))
        sleeps = []
        W.supervise({}, once=True, sleep=sleeps.append, start=svc)
        self.assertEqual(started, ["mongod", "worker"]); self.assertEqual(sleeps, [8])         # worker waits for the database
        self.assertEqual(open(os.path.join(W.RUN, "worker.pid")).read(), "101")
        procs["worker"].die(1)
        n = {"i": 0}
        def sleep(s):
            n["i"] += 1
            if n["i"] > 1: raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt): W.supervise({}, sleep=sleep, start=svc)
        self.assertEqual(started.count("worker"), 2)                                            # restarted once, mongod left alone
        self.assertEqual(started.count("mongod"), 2)                                            # (a new supervisor run starts both fresh)

    def test_pid_helpers_never_signal_on_bad_input(self):
        self.assertFalse(P.pid_alive(None)); self.assertFalse(P.pid_alive(0))
        if not P.IS_WIN: self.assertTrue(P.pid_alive(os.getpid()))


if __name__ == "__main__":
    unittest.main()
