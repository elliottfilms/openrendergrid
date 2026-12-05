import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "farm"))
import farm_cli as cli

JOBS = [{"id": "a" * 24, "name": "alpha", "status": "Active", "done": 1, "total": 4, "failed": 0},
        {"id": "b" * 24, "name": "beta", "status": "Completed", "done": 4, "total": 4, "failed": 0},
        {"id": "b" * 23 + "c", "name": "beta", "status": "Active", "done": 0, "total": 2, "failed": 1}]
STATE = {"farm": "up", "workers": [{"name": "m1", "state": "Idle", "rendering": []}], "jobs": JOBS}


class CliTests(unittest.TestCase):
    def setUp(self):
        self.sent, self.out = [], []
        def fake(method, path, body=None):
            self.sent.append((method, path, body))
            return STATE if path == "/api/state" else ({"ok": True, "id": "x" * 24, "text": "log"} if path != "/api/fail" else {"error": "nope"})
        cli.call = fake

    def run_cli(self, *argv):
        return cli.main(list(argv), out=self.out.append)

    def test_resolve_by_prefix_and_name(self):
        ids, bad = cli.resolve(JOBS, ["alpha", "bbbb"])
        self.assertEqual(ids, ["a" * 24]); self.assertIn("ambiguous", bad[0])

    def test_list_and_status(self):
        self.assertEqual(self.run_cli("list"), 0); self.assertIn("alpha", self.out[0])
        self.out.clear(); self.assertEqual(self.run_cli("status"), 0); self.assertIn("m1", self.out[0])

    def test_pause_sends_suspend(self):
        self.assertEqual(self.run_cli("pause", "alpha"), 0)
        self.assertEqual(self.sent[-1], ("POST", "/api/job", {"action": "suspend", "ids": ["a" * 24]}))

    def test_cancel_requires_yes(self):
        import builtins; real = builtins.input; builtins.input = lambda *_: "n"
        try:
            self.assertEqual(self.run_cli("cancel", "alpha"), 1)
            self.assertFalse([s for s in self.sent if s[1] == "/api/job"])
            self.assertEqual(self.run_cli("cancel", "alpha", "--yes"), 0)
            self.assertEqual(self.sent[-1][2]["action"], "delete")
        finally:
            builtins.input = real

    def test_ambiguous_job_is_an_error(self):
        self.assertEqual(self.run_cli("resume", "beta"), 1); self.assertIn("ambiguous", self.out[-1])

    def test_logs(self):
        self.assertEqual(self.run_cli("logs", "alpha", "-n", "5"), 0)
        self.assertIn("/api/joblog?id=" + "a" * 24 + "&tail=5", self.sent[-1][1])

    def test_submit_file(self):
        import json, tempfile
        f = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False); json.dump({"scene": "/x"}, f); f.close()
        try:
            self.assertEqual(self.run_cli("submit", f.name), 0)
            self.assertEqual(self.sent[-1][:2], ("POST", "/api/submit"))
        finally:
            os.unlink(f.name)


if __name__ == "__main__":
    unittest.main()
