"""`review mutations`: which weaker policies a history of recorded runs tells apart from the original."""

import contextlib
import copy
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from jsonschema import Draft202012Validator

from http_release_gate import review as R

ROOT = Path(__file__).resolve().parents[1]
D = ROOT / "examples" / "policy-review"
RUNS = D / "history"
MAIN = D / "main.json"
SCHEMA = json.loads((ROOT / "docs/policy-mutations-v1.schema.json").read_text(encoding="utf-8"))
P95, P99, RATE = "p(95)<=250 ms", "p(99)<=400 ms", "rate<0.05"


class PolicyMutationTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name)

    def main(self, command, *args):
        """Exit code, standard output and standard error."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = command(list(map(str, args)))
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def mutate(self, *options, policy=MAIN, history=RUNS / "history.json", folder=RUNS):
        args = ("--manifest", history, "--check", "checkout-smoke", "--evidence", folder)
        return self.main(R.main, "mutations", policy, *args, *options)

    def report(self, **options):
        code, out, _ = self.mutate("--format", "json-v1", **options)
        report = json.loads(out)
        Draft202012Validator(SCHEMA).validate(report)
        return code, report

    def policy(self, durations, rates=()):
        file = self.tmp / "policy.json"
        thresholds = {R.DURATION: list(durations), R.FAILED: list(rates)}
        file.write_text(json.dumps({"thresholds": {key: rows for key, rows in thresholds.items() if rows}}))
        return file

    def history(self, **runs):
        """A history of made-up runs, each given as its latencies and how many of the first requests failed."""
        rows = []
        for release, (values, bad) in runs.items():
            lines = [{"type": "Metric", "metric": m, "data": {"name": m, "type": t}} for m, t in R.POINTS.items()]
            for i, value in enumerate(values):
                for metric, x in ((R.DURATION, value), (R.FAILED, int(i < bad))):
                    data = {"time": f"2026-12-01T09:00:{i:02}Z", "value": x, "tags": {}}
                    lines.append({"type": "Point", "metric": metric, "data": data})
            raw = "\n".join(map(json.dumps, lines)).encode()
            (self.tmp / f"{release}.ndjson").write_bytes(raw)
            digest = hashlib.sha256(raw).hexdigest()
            manifest = {"version": 1, "check": "checkout-smoke", "count": len(values), "sha256": digest}
            rows.append({"release": release, "manifest": manifest})
        file = self.tmp / "history.json"
        file.write_text(json.dumps({"version": 1, "runs": rows}))
        return {"history": file, "folder": self.tmp}

    def test_only_the_limit_that_blocked_a_run_is_shown_to_matter(self):
        before = MAIN.read_bytes()
        with mock.patch("socket.socket", side_effect=AssertionError):
            code, report = self.report()
        self.assertEqual((code, report["review"], report["authorizes_deployment"]), (1, "GAPS_FOUND", False))
        self.assertEqual(report["totals"], {"detected": 2, "undetected": 4, "unsupported": 0})
        self.assertEqual(
            [
                (row["limit"], row["mutation"], row["mutated_limit"], row["detecting_runs"])
                for row in report["mutations"]
            ],
            [
                (P95, "remove", None, []),
                (P95, "double", "p(95)<=500 ms", []),
                (P99, "remove", None, ["2026-12-01"]),
                (P99, "double", "p(99)<=800 ms", ["2026-12-01"]),
                (RATE, "remove", None, []),
                (RATE, "double", "rate<0.1", []),
            ],
        )
        self.assertEqual([row["original"]["decision"] for row in report["runs"]], ["BLOCK", "PASS", "PASS"])
        self.assertEqual(MAIN.read_bytes(), before)
        self.assertEqual(self.report(), (code, report))

    def test_a_mutation_decides_as_the_edited_policy_does(self):
        slow, failed = ([100] * 18 + [300, 300], 0), ([100] * 20, 1)
        both = ([100] * 18 + [600, 600], 3)
        options = self.history(quiet=([100] * 20, 0), slow=slow, failed=failed, both=both)
        durations, rates = {"p(95)": 250, "p(99)": 400}, {"rate": 0.05}

        def written(limits):
            return [f"{name}{'<' if name == 'rate' else '<='}{cap}" for name, cap in limits.items()]

        def decisions(durations, rates):
            policy = self.policy(written(durations), written(rates))
            found = {}
            for run in json.loads(options["history"].read_text())["runs"]:
                evidence = self.tmp / f"{run['release']}.ndjson"
                code, _, _ = self.main(R.evaluate, policy, "--count", 20, "--evidence", evidence)
                found[run["release"]] = code
            return found

        original = decisions(durations, rates)
        self.assertEqual(original, {"quiet": 0, "slow": 1, "failed": 1, "both": 1})
        expected = []
        for name in (*durations, *rates):
            for factor in (None, 2):
                edited = [
                    {key: cap * (factor if key == name else 1) for key, cap in side.items() if factor or key != name}
                    for side in (durations, rates)
                ]
                expected.append([run for run, code in decisions(*edited).items() if code != original[run]])
        _, report = self.report(policy=self.policy(written(durations), written(rates)), **options)
        self.assertEqual([row["detecting_runs"] for row in report["mutations"]], expected)
        self.assertEqual(expected, [["slow"], ["slow"], [], [], ["failed"], ["failed"]])

    def test_a_limit_hidden_by_another_one_is_a_gap_of_its_own(self):
        code, report = self.report(**self.history(slow=([600] * 20, 0)))
        self.assertEqual((code, report["totals"]["detected"]), (1, 0))
        exceeded = {row["limit"]: row["exceeded_runs"] for row in report["mutations"]}
        self.assertEqual(exceeded, {P95: ["slow"], P99: ["slow"], RATE: []})
        _, out, _ = self.mutate(history=self.tmp / "history.json", folder=self.tmp)
        self.assertIn(f"{P95} removed | UNDETECTED | exceeded in slow, still blocked", out)
        self.assertIn(f"{RATE} removed | UNDETECTED | no run exceeds the limit", out)

    def test_every_mutation_detected(self):
        code, report = self.report(policy=self.policy(["p(99)<=400"]))
        self.assertEqual((code, report["review"]), (0, "ALL_DETECTED"))
        self.assertEqual(report["totals"], {"detected": 2, "undetected": 0, "unsupported": 0})

    def test_a_limit_without_a_looser_one_is_unsupported(self):
        options = self.history(failed=([100] * 20, 1))
        for limits, doubled in (
            ((["p(95)<=3600000"], ["rate<=0"]), [None, None]),
            ((["p(95)<=0"], ["rate<=1"]), [None, None]),
            ((["p(95)<=1800001"], ["rate<=0.6"]), ["p(95)<=3600000 ms", "rate<=1"]),
        ):
            with self.subTest(limits=limits):
                _, report = self.report(policy=self.policy(*limits), **options)
                rows = [row for row in report["mutations"] if row["mutation"] == "double"]
                self.assertEqual([row["mutated_limit"] for row in rows], doubled)
                self.assertEqual({row["result"] for row in rows}, {"UNDETECTED" if doubled[0] else "UNSUPPORTED"})
        # An unsupported mutation is in no count of the supported ones.
        code, report = self.report(policy=self.policy([], ["rate<=0"]), **options)
        self.assertEqual((code, report["totals"]), (0, {"detected": 1, "undetected": 0, "unsupported": 1}))
        _, out, _ = self.mutate(policy=self.tmp / "policy.json", **options)
        self.assertIn("1 of 1 supported mutations detected by 1 recorded run, 1 unsupported", out)

    def test_an_invalid_run_leaves_no_result(self):
        for policy in (MAIN, self.policy(["p(99)<=400"])):
            code, report = self.report(policy=policy, history=RUNS / "mixed-up.json")
            self.assertEqual((code, report["review"]), (2, "INCOMPLETE"))
            last = report["runs"][-1]
            self.assertEqual(last, {"release": "2026-12-22", "original": None, "problem": "hash_mismatch"})
            self.assertNotIn("2026-12-22", json.dumps(report["mutations"]))

    def test_invalid_input_has_no_report(self):
        empty, group = self.tmp / "empty.json", self.tmp / "group.json"
        empty.write_text('{"thresholds": {}}')
        group.write_text('{"thresholds": {"http_req_duration{name:HIDDEN}": ["p(95)<=1"]}}')
        for options in ({"policy": empty}, {"policy": group}, {"policy": RUNS / "history.json"}, {"history": MAIN}):
            with self.subTest(options=options):
                code, out, err = self.mutate(**options)
                self.assertEqual((code, out), (2, ""))
                self.assertNotIn("HIDDEN", err)
        for extra in ((MAIN,), ("--json",), ("--count", 20)):
            self.assertEqual(self.mutate(*extra)[:2], (2, ""))

    def test_text_and_summary(self):
        for history, status, headline in (("history.json", 1, "gaps found"), ("mixed-up.json", 2, "incomplete")):
            code, text, _ = self.mutate(history=RUNS / history)
            self.assertEqual(code, status)
            self.assertIn("2 of 6 supported mutations detected by 3 recorded runs, 0 unsupported", text)
            self.assertIn(f"{P99} removed | DETECTED | PASS instead of BLOCK for 2026-12-01\n", text)
            self.assertIn("2026-12-01 | BLOCK | violated: p(99)<=400 ms\n", text)
            code, page, _ = self.mutate("--markdown", history=RUNS / history)
            self.assertEqual((code, page.splitlines()[0]), (status, f"### Policy mutations: {headline}"))
            self.assertIn(f"| {P95} | doubled to p(95)<=500 ms | undetected | no run exceeds the limit |", page)
            for out in (text, page):
                self.assertEqual("the evidence has another hash than the manifest" in out, status == 2)
                self.assertNotIn("%", out)

    def test_the_schema_lists_every_field_and_requires_it(self):
        Draft202012Validator.check_schema(SCHEMA)
        validator = Draft202012Validator(SCHEMA)
        _, report = self.report(history=RUNS / "mixed-up.json")
        places = [
            (),
            ("totals",),
            ("mutations", 0),
            ("mutations", 3),
            ("runs", 0),
            ("runs", 0, "original"),
            ("runs", 3),
        ]
        for path in places:
            node = report
            for key in path:
                node = node[key]
            for field in (*node, "undocumented"):
                changed = target = copy.deepcopy(report)
                for key in path:
                    target = target[key]
                if field in target:
                    del target[field]
                else:
                    target[field] = 1
                with self.subTest(path=path, field=field):
                    self.assertFalse(validator.is_valid(changed))
        changed = copy.deepcopy(report)
        changed["mutations"][2]["result"] = "UNDETECTED"
        self.assertFalse(validator.is_valid(changed))


if __name__ == "__main__":
    unittest.main()
