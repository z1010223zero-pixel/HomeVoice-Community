import io
import os
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from tools import check_privacy, eval_benchmark, verify_release


class BenchmarkEdges(unittest.TestCase):
    def test_bad_inputs_exit_two_before_scoring_without_echo(self):
        raw = (eval_benchmark.ROOT / "tests/fixtures/cn_voice_benchmark.json").read_text("utf8")
        for extra in ('"private":0,"private":1', '"private":NaN', '"private":Infinity',
                      '"private":1e999', r'"private":"\ud800"', '"private":' + '[' * 2000):
            self.check_invalid(raw.replace("{", "{" + extra + ",", 1))
        self.check_invalid(FileNotFoundError("private"))

    def check_invalid(self, data):
        with self.subTest(kind=type(data).__name__), patch.object(sys, "argv", ["bench", "--strict"]), \
                patch.object(eval_benchmark, "load_jarvis_config"), \
                patch.object(Path, "read_text", side_effect=[data]), \
                patch.object(eval_benchmark, "evaluate") as score, redirect_stderr(io.StringIO()) as err:
            with self.assertRaises(SystemExit) as caught:
                eval_benchmark.main()
            self.assertEqual(2, caught.exception.code)
            self.assertNotIn("private", err.getvalue())
            score.assert_not_called()


class ReleaseEdges(unittest.TestCase):
    metadata = '[project]\nversion="1.2.3"'

    def test_missing_invalid_or_ambiguous_versions(self):
        for data in (PermissionError("private"), "[project]", '[other]\nversion="1.2.3"',
                     self.metadata + '\nversion="private"', '[project]\nversion="１.２.３"'):
            self.reject([data], "version" if isinstance(data, str) and "１" in data else "metadata")

    def reject(self, files, expected):
        with patch.dict(os.environ, GITHUB_REF_TYPE="branch"), \
                patch.object(Path, "read_text", side_effect=files), self.assertRaises(SystemExit) as caught:
            verify_release.main()
        self.assertIn(expected, str(caught.exception))
        self.assertNotIn("private", str(caught.exception))

    def test_prefix_heading_and_bad_link(self):
        for bad in ("版本 1.2.30", "版本 1.2.3-rc", "版本 1.2.3 [x](private\x00)"):
            self.reject([self.metadata, bad], "README.md")
        self.reject([self.metadata, "版本 1.2.3", "### 1.2.3\n"], "CHANGELOG.md")

    def test_matching_tag_and_final_heading_without_newline(self):
        files = [self.metadata, "版本 1.2.3", "## 1.2.3", "源码版本为 1.2.3。",
                 '"version": "1.2.3"', 'versionName = "1.2.3"']
        with patch.dict(os.environ, GITHUB_REF_TYPE="tag", GITHUB_REF_NAME="v1.2.3"), \
                patch.object(Path, "read_text", side_effect=files), redirect_stdout(io.StringIO()) as out:
            self.assertIsNone(verify_release.main())
        self.assertIn("links OK", out.getvalue())


class PrivacyEdges(unittest.TestCase):
    def scan(self, content):
        root = Path.cwd().resolve()
        with patch.object(check_privacy, "_list_files", return_value=[root / "fixture.txt"]), \
                patch.object(Path, "read_bytes", return_value=content), redirect_stdout(io.StringIO()) as out:
            code = check_privacy.main(["--no-git"])
        return code, out.getvalue()

    def test_thresholds_and_redaction(self):
        for prefix, size in (("sk-", 20), ("ghp_", 20), ("AI" + "za", 25)):
            sample = prefix + "x" * size
            self.assertEqual(0, self.scan(sample[:-1].encode())[0])
            code, output = self.scan(sample.encode())
            self.assertEqual(1, code)
            self.assertIn("[REDACTED]", output)
            self.assertTrue(sample not in output)

    def test_private_range_and_binary_exclusion(self):
        for octet, expected in ((15, 0), (16, 1), (31, 1), (32, 0)):
            data = f"172.{octet}.0.1".encode()
            self.assertEqual(expected, self.scan(data)[0])
            self.assertEqual(0, self.scan(b"\0" + data)[0])
