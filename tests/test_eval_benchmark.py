import io
import json
import sys
import unittest
from unittest.mock import patch

from tools import eval_benchmark as benchmark


class BenchmarkTests(unittest.TestCase):
    def setUp(self):
        fixture = benchmark.ROOT / "tests/fixtures/cn_voice_benchmark.json"
        self.cases = json.loads(fixture.read_text(encoding="utf-8"))

    def run_cli(self, raw, *flags):
        with patch.object(benchmark, "load_jarvis_config"), \
                patch.object(benchmark.Path, "read_text", return_value=raw), \
                patch.object(sys, "argv", ["eval_benchmark", *flags]), \
                patch.object(sys, "stdout", io.StringIO()), \
                patch.object(sys, "stderr", io.StringIO()):
            return benchmark.main()

    def assert_invalid(self, raw):
        with patch.object(benchmark, "evaluate") as score:
            with self.assertRaises(SystemExit) as error:
                self.run_cli(raw)
            self.assertEqual(error.exception.code, 2)
            score.assert_not_called()

    def test_corrupt_json_and_wrong_shape(self):
        for raw in ("[{", "null", "{}", "[null]"):
            with self.subTest(raw=raw):
                self.assert_invalid(raw)

    def test_missing_fields_rejected_before_scoring(self):
        repeat = next(c for c in self.cases if c["group"] == "repeat")
        for case, field in [(repeat, k) for k in ("id", "group", "text", "expect", "turn_id")] + [
                (repeat["expect"], "service"), (repeat["expect"], "entity_id")]:
            with self.subTest(field=field), patch.dict(case):
                del case[field]
                self.assert_invalid(json.dumps(self.cases))

    def test_duplicate_ids(self):
        self.cases[-1]["id"] = self.cases[0]["id"]
        self.assert_invalid(json.dumps(self.cases))

    def test_only_strict_fails_on_one_miss(self):
        raw = json.dumps(self.cases)
        for flags, misses, expected in [((), 1, 0), (("--strict",), 1, 1), (("--strict",), 0, 0)]:
            scores = [(False, 0, 0)] * misses + [(True, 0, 0)] * (len(self.cases) - misses)
            with self.subTest(flags=flags, misses=misses), patch.object(benchmark, "evaluate", side_effect=scores):
                self.assertEqual(self.run_cli(raw, *flags), expected)
