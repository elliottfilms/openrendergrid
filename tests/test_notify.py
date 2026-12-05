import http.server, json, os, sys, tempfile, threading, unittest
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "farm"))
import farm_notify as n


def job(i, status, done=1, total=2, failed=0):
    return {"id": i, "name": f"job-{i}", "status": status, "done": done, "total": total, "failed": failed}


class DetectTests(unittest.TestCase):
    def test_only_new_completions(self):
        prev = {"a": "Rendering", "b": "Completed", "c": "Rendering"}
        ev = n.detect_events(prev, [job("a", "Completed", 2), job("b", "Completed", 2), job("c", "Rendering"), job("d", "Completed")])
        self.assertEqual([e["id"] for e in ev], ["a"])     # b was already done, d is unknown (first seen)

    def test_failed(self):
        ev = n.detect_events({"a": "Rendering"}, [job("a", "Failed", 1, 4, 3)])
        self.assertEqual(ev[0]["kind"], "failed")
        self.assertIn("3 failed", n.format_payload(ev[0])["content"])

    def test_failed_while_still_running_is_not_announced(self):
        j = job("a", "Failed", 1, 4, 1); j["rendering"] = 2
        self.assertEqual(n.detect_events({"a": "Rendering"}, [j]), [])
        j2 = job("a", "Failed", 1, 4, 1)          # 1 done + 1 failed of 4: two tasks still queued
        self.assertEqual(n.detect_events({"a": "Rendering"}, [j2]), [])

    def test_payload_shapes(self):
        e = {"name": "x", "kind": "completed", "done": 2, "total": 2, "failed": 0}
        self.assertEqual(list(n.format_payload(e, "https://discord.com/api/webhooks/1/x")), ["content"])
        self.assertEqual(list(n.format_payload(e, "https://x.webhook.office.com/abc")), ["text"])


class NotifierTests(unittest.TestCase):
    def setUp(self):
        self.f = tempfile.NamedTemporaryFile("w", delete=False); self.f.close()
        self.sent = []

    def tearDown(self):
        os.unlink(self.f.name)

    def make(self, url):
        open(self.f.name, "w").write(url)
        return n.Notifier(self.f.name, sender=lambda u, p: self.sent.append((u, p)))

    def test_first_poll_is_silent_then_notifies_once(self):
        nt = self.make("https://example.invalid/hook")
        self.assertEqual(nt.check([job("a", "Rendering")]), [])
        self.assertEqual(len(nt.check([job("a", "Completed", 2)])), 1)
        self.assertEqual(nt.check([job("a", "Completed", 2)]), [])
        self.assertEqual(len(self.sent), 1)

    def test_disabled_without_url(self):
        nt = self.make("")
        nt.check([job("a", "Rendering")]); nt.check([job("a", "Completed", 2)])
        self.assertEqual(self.sent, [])

    def test_post_refuses_plain_http_by_default(self):
        self.assertFalse(n.post("http://example.invalid/x", {}))

    def test_real_http_post_to_local_server(self):
        got = []
        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                got.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(204); self.end_headers()
            def log_message(self, *a): pass
        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            ok = n.post(f"http://127.0.0.1:{srv.server_port}/hook", {"content": "hi"}, allow_http=True)
        finally:
            srv.shutdown()
        self.assertTrue(ok); self.assertEqual(got, [{"content": "hi"}])

    def test_dead_url_never_raises(self):
        self.assertFalse(n.post("https://127.0.0.1:9/none", {}, timeout=1))


if __name__ == "__main__":
    unittest.main()
