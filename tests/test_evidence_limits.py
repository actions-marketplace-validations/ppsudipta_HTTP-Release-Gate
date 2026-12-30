import sys
import tempfile
import tracemalloc
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tools")]

import benchmark_evidence as B

from http_release_gate import review as R

SAMPLES = 10000


class EvidenceLimitTests(unittest.TestCase):
    """The reader at its documented limits, on a synthetic run."""

    @classmethod
    def setUpClass(cls):
        cls.lines = list(B.evidence(SAMPLES, 9))

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name, "evidence.ndjson")

    def write(self, lines):
        self.file.write_text("".join(lines), encoding="utf-8")
        return self.file

    def test_a_run_at_the_limits_keeps_its_values_in_little_memory(self):
        file = self.write(self.lines)
        self.assertGreater(file.stat().st_size, 0.9 * R.MAX_EVIDENCE)
        tracemalloc.start()
        try:
            values, failed, _ = R.observations(file, SAMPLES)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertEqual(values, [300.5 if i % 100 == 99 else 100 + i % 50 for i in range(SAMPLES)])
        self.assertEqual(failed, SAMPLES // 50)
        result = R.verdict(R.k6(B.POLICY, SAMPLES), sorted(values), failed)
        # Ranks 9499.05 and 9899.01 of k6's interpolation, counted from 0: the 100 slow requests start at 9900.
        self.assertEqual((result["decision"], result["violated"]), ("PASS", []))
        self.assertAlmostEqual(result["p95_ms"], 147)
        self.assertAlmostEqual(result["p99_ms"], 149 + 0.01 * (300.5 - 149))
        # A copy of the tags for each of the 20,000 points takes 33 MiB, one for all of them about 3.
        self.assertLess(peak, 10 * 2**20)

    def test_broken_runs_at_the_limits_are_refused(self):
        last = len(self.lines) - 8  # the duration of the last request; its failure point is the next line
        self.assertIn(R.DURATION, self.lines[last])
        broken = {
            "unmatched time": [*self.lines[:last], self.lines[last].replace("+00:00", "+01:00"), *self.lines[last + 1 :]],
            "unmatched tag": [*self.lines[:last], self.lines[last].replace("tag8", "tag9"), *self.lines[last + 1 :]],
            "missing failure point": [*self.lines[: last + 1], *self.lines[last + 2 :]],
            "duplicate": [*self.lines[:last], self.lines[last - 8], *self.lines[last + 1 :]],
            "malformed last line": [*self.lines[:-1], self.lines[-1][:-3]],
            "one sample too many": [*self.lines, self.lines[last].replace("+00:00", "+01:00")],
        }
        for name, lines in broken.items():
            with self.subTest(name), self.assertRaises(R.INVALID):
                R.observations(self.write(lines), SAMPLES)

    def test_the_size_limit_is_exact(self):
        lines = list(B.evidence(20, 1))
        file = self.write(lines)
        for limit, accepted in ((file.stat().st_size, True), (file.stat().st_size - 1, False)):
            with self.subTest(accepted=accepted), mock.patch.object(R, "MAX_EVIDENCE", limit):
                if accepted:
                    self.assertEqual(len(R.observations(file, 20)[0]), 20)
                else:
                    with self.assertRaises(R.INVALID):
                        R.observations(file, 20)

    def test_different_tags_stay_different(self):
        # The same instant under two sets of tags is two requests; under one set it is a duplicate.
        lines = list(B.evidence(1, 2))
        other = [line.replace("tag1", "tag2") for line in lines[2:]]
        self.assertEqual(len(R.observations(self.write([*lines, *other]), 2)[0]), 2)
        with self.assertRaises(R.INVALID):
            R.observations(self.write([*lines, *lines[2:]]), 2)


if __name__ == "__main__":
    unittest.main()
