"""One broken machine must not stop a render: display check, and taking a failing machine off a job."""
import os, sys, time, socket, tempfile, shutil, unittest

BIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "farm")
sys.path.insert(0, BIN)
import farm_guard as G    # noqa: E402


def report(worker, when, msg="Process returned non-zero exit code '1'"):
    return f"Error\nError: {msg}\nDetails\nDate: {time.strftime('%m/%d/%Y %H:%M:%S', time.localtime(when))}\nWorker Information\nWorker Name: {worker}\n"


class Display(unittest.TestCase):
    def test_no_display_or_remote_display_is_left_alone(self):
        self.assertTrue(G.display_ok({})); self.assertTrue(G.display_ok({"DISPLAY": "somehost:0"}))

    def test_dead_and_live_x_sockets(self):
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d, True)
        self.assertFalse(G.display_ok({"DISPLAY": ":7"}, sockdir=d))                       # the desktop session is gone: no socket
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM); srv.bind(os.path.join(d, "X7")); srv.listen(1); self.addCleanup(srv.close)
        self.assertTrue(G.display_ok({"DISPLAY": ":7.0"}, sockdir=d)); self.assertTrue(G.display_ok({"DISPLAY": "unix:7"}, sockdir=d))


class DeadDisplays(unittest.TestCase):
    def test_only_machines_that_answer_false_are_dead_and_unreachable_ones_are_not(self):
        G._cache.clear()
        def run(h):
            if h == "pcX": raise OSError("ssh failed")
            return "False\n" if h in ("pcB", "pcC") else "True\n"
        self.assertEqual(G.dead_display_machines(["pcA", "pcB", "pcC", "pcX"], run=run), ["pcB", "pcC"])

    def test_answers_are_remembered_briefly(self):
        G._cache.clear(); n = {"c": 0}
        def run(h): n["c"] += 1; return "False"
        G.dead_display_machines(["pcA"], run=run, clock=lambda: 100); G.dead_display_machines(["pcA"], run=run, clock=lambda: 130); self.assertEqual(n["c"], 1)
        G.dead_display_machines(["pcA"], run=run, clock=lambda: 200); self.assertEqual(n["c"], 2)


class GuardCase(unittest.TestCase):
    def setUp(self):
        self.now = 10_000_000.0; self.calls = []; self.files = {}
        self.job = {"JobWhitelistFlag": "True", "JobListedSlaves": "pcA,pcB,pcC"}
        def dl(*a):
            self.calls.append(a)
            if a[0] == "-GetJobErrorReportFilenames": return "\n".join(self.files)
            if a[0] == "-GetJob": return "\n".join(f"{k}={v}" for k, v in self.job.items())
            return ""
        self.g = G.Guard(dl, window=600, limit=4, clock=lambda: self.now, reader=lambda p: self.files[p])

    def add(self, n, worker, age=5, msg="Process returned non-zero exit code '1'"):
        for i in range(n): self.files[f"/r/{len(self.files)}.bz2"] = report(worker, self.now - age - i, msg)

    def test_a_machine_that_keeps_failing_is_taken_off_the_job(self):
        self.add(5, "pcB", msg="Qt Error: no platform plugin"); self.add(1, "pcA")
        hit = self.g.scan("J1"); self.assertEqual([(h[1], h[2]) for h in hit], [("pcB", 5)])
        self.assertIn(("-SetJobMachineLimitListedSlaves", "J1", "pcA,pcC"), self.calls)
        self.assertEqual(self.g.scan("J1"), [])                                                   # only once

    def test_scattered_errors_across_machines_exclude_nobody(self):
        for w in ("pcA", "pcB", "pcC"): self.add(3, w)
        self.assertEqual(self.g.scan("J1"), []); self.assertFalse([c for c in self.calls if c[0] == "-SetJobMachineLimitListedSlaves"])

    def test_old_errors_do_not_count(self):
        self.add(8, "pcB", age=3600); self.assertEqual(self.g.scan("J1"), [])

    def test_never_empties_the_job_or_touches_a_blacklist_job(self):
        self.job["JobListedSlaves"] = "pcB"; self.add(6, "pcB"); self.assertEqual(self.g.scan("J1"), [])
        self.job.update(JobListedSlaves="pcA,pcB", JobWhitelistFlag="False"); self.g = G.Guard(self.g.dl, clock=lambda: self.now, reader=self.g.reader); self.assertEqual(self.g.scan("J1"), [])

    def test_reports_are_read_only_once(self):
        self.add(2, "pcA"); reads = []; self.g.reader = lambda p: (reads.append(p), self.files[p])[1]
        self.g.scan("J1"); self.g.scan("J1"); self.assertEqual(len(reads), 2)


if __name__ == "__main__":
    unittest.main()
