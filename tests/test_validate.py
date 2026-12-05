import os, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "farm"))
import farm_validate as v


class ValidateTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def write(self, name, data):
        p = os.path.join(self.d, name)
        with open(p, "wb") as fh:
            fh.write(data)
        return p

    def test_missing(self):
        self.assertEqual(v.check_file(os.path.join(self.d, "nope.exr")), "missing")

    def test_tiny_exr_rejected(self):
        self.assertIn("bytes", v.check_file(self.write("a.exr", v.EXR_MAGIC + b"x")))

    def test_bad_header_rejected(self):
        self.assertEqual(v.check_file(self.write("b.exr", b"NOTEXR!!" + b"0" * 1000)), "not a valid EXR header")

    def test_good_exr(self):
        self.assertIsNone(v.check_file(self.write("c.exr", v.EXR_MAGIC + b"0" * 1000)))

    def test_non_exr_small_threshold(self):
        self.assertIsNone(v.check_file(self.write("d.bgeo.sc", b"0" * 64)))

    def test_validate_reports_each_bad_frame(self):
        good = self.write("g.exr", v.EXR_MAGIC + b"0" * 1000)
        bad = v.validate({1: good, 2: os.path.join(self.d, "gone.exr"), 3: self.write("t.exr", b"zz")})
        self.assertEqual([f for f, _ in bad], [2, 3])

    def test_min_bytes_override(self):
        good = self.write("g.exr", v.EXR_MAGIC + b"0" * 1000)
        self.assertIn("bytes", v.check_file(good, min_bytes=10**9))


if __name__ == "__main__":
    unittest.main()
