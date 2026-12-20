"""A machine vouches for itself in the shared known_hosts: only its own entries, safely, with no network input."""
import os, sys, tempfile, shutil, unittest, threading

BIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "farm")
sys.path.insert(0, BIN)
import farm_trust as T    # noqa: E402


class Trust(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.t, True)
        self.keys = os.path.join(self.t, "etc-ssh"); os.makedirs(self.keys); self.kh = os.path.join(self.t, "ssh", "known_hosts")

    def setkeys(self, ed="AAAAed1", ec="AAAAec1"):
        open(self.keys + "/ssh_host_ed25519_key.pub", "w").write(f"ssh-ed25519 {ed} root@pcA\n"); open(self.keys + "/ssh_host_ecdsa_key.pub", "w").write(f"ecdsa-sha2-nistp256 {ec} root@pcA\n")
        open(self.keys + "/ssh_host_rsa_key", "w").write("PRIVATE KEY MUST NEVER BE READ")                       # only *.pub files are ever read

    def test_adds_then_is_idempotent(self):
        self.setkeys(); self.assertEqual(T.trust_self(self.kh, self.keys, ["pcA", "pcA.lab.example"]), "added")
        body = open(self.kh).read(); self.assertIn("pcA,pcA.lab.example ssh-ed25519 AAAAed1", body); self.assertEqual(body.count("\n"), 2)
        self.assertEqual(T.trust_self(self.kh, self.keys, ["pcA", "pcA.lab.example"]), "unchanged"); self.assertEqual(open(self.kh).read(), body)
        self.assertEqual(oct(os.stat(self.kh).st_mode & 0o777), "0o600"); self.assertNotIn("PRIVATE", body)

    def test_other_machines_and_other_lines_are_never_touched(self):
        os.makedirs(os.path.dirname(self.kh)); open(self.kh, "w").write("pcB ssh-ed25519 KEYB\n# a comment\ngithub.com ssh-rsa KEYGH\npcAB ssh-ed25519 LOOKALIKE\n")
        self.setkeys(); T.trust_self(self.kh, self.keys, ["pcA"]); body = open(self.kh).read()
        for keep in ("pcB ssh-ed25519 KEYB", "# a comment", "github.com ssh-rsa KEYGH", "pcAB ssh-ed25519 LOOKALIKE"): self.assertIn(keep, body)

    def test_a_reimaged_machine_replaces_only_its_own_stale_entry(self):
        self.setkeys(); T.trust_self(self.kh, self.keys, ["pcA"]); open(self.kh, "a").write("pcB ssh-ed25519 KEYB\n")
        self.setkeys(ed="AAAAed2", ec="AAAAec2"); self.assertEqual(T.trust_self(self.kh, self.keys, ["pcA"]), "replaced")
        body = open(self.kh).read(); self.assertIn("AAAAed2", body); self.assertNotIn("AAAAed1", body); self.assertIn("pcB ssh-ed25519 KEYB", body)

    def test_no_keys_means_nothing_is_written(self):
        self.assertEqual(T.trust_self(self.kh, self.keys, ["pcA"]), "no-keys"); self.assertFalse(os.path.exists(self.kh))

    def test_many_machines_at_once_lose_nobody(self):
        self.setkeys(); errs = []
        def one(i):
            try:
                d = os.path.join(self.t, f"k{i}"); os.makedirs(d); open(d + "/ssh_host_ed25519_key.pub", "w").write(f"ssh-ed25519 KEY{i} r\n"); T.trust_self(self.kh, d, [f"pc{i:02d}"])
            except Exception as e: errs.append(e)
        th = [threading.Thread(target=one, args=(i,)) for i in range(26)]; [x.start() for x in th]; [x.join() for x in th]
        self.assertEqual(errs, []); body = open(self.kh).read()
        for i in range(26): self.assertIn(f"pc{i:02d} ssh-ed25519 KEY{i}", body)


if __name__ == "__main__":
    unittest.main()
