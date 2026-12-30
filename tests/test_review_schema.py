"""Hold docs/policy-review-v1.schema.json to what `review --format json-v1` prints."""

import contextlib
import copy
import io
import json
import tempfile
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator

from http_release_gate import review as R

ROOT = Path(__file__).resolve().parents[1]
D = ROOT / "examples" / "policy-review"
SCHEMA = json.loads((ROOT / "docs/policy-review-v1.schema.json").read_text(encoding="utf-8"))
MAIN, PR, KEEP = (D / name for name in ("main.json", "pr.json", "keep-p99.json"))
RECORDED = ("--count", 20, "--evidence", D / "checkout.ndjson")
MANIFEST = ("--manifest", D / "checkout.manifest.json", "--check", "checkout-smoke")
GROUPS = ("--count", 40, "--group", "checkout=20", "--group", "search=20", "--evidence", D / "groups.ndjson")
# The command, its exit code and the changes among its synthetic cases.
BOTH = {"NEWLY_ACCEPTED", "NEWLY_BLOCKED"}
CASES = {
    "recorded disagreement": (("k6", MAIN, PR, *RECORDED), 1, BOTH),
    "recorded agreement": (("k6", MAIN, KEEP, *RECORDED), 0, {"NEWLY_BLOCKED"}),
    "with a manifest": (("k6", MAIN, PR, *RECORDED, *MANIFEST), 1, BOTH),
    "groups": (("k6", D / "groups-main.json", D / "groups-pr.json", *GROUPS), 1, BOTH),
    "synthetic only": (("k6", MAIN, PR, "--count", 20), 1, BOTH),
    "no relaxation": (("k6", MAIN, MAIN, "--count", 20), 0, set()),
    "demo": (("demo",), 1, BOTH),
    "native": (("gate", D / "base.yml", D / "change.yml"), 1, {"NEWLY_ACCEPTED"}),
    "weaker response check": (("gate", D / "with-key.yml", D / "without-key.yml"), 1, {"NEWLY_ACCEPTED"}),
    "weaker array length": (("gate", D / "list.yml", D / "list-change.yml"), 1, {"NEWLY_ACCEPTED"}),
    "stricter response check": (("gate", D / "without-key.yml", D / "with-key.yml"), 0, {"NEWLY_BLOCKED"}),
    "several endpoints": (("gate", D / "suite.yml", D / "suite-change.yml"), 1, BOTH),
}


def objects(node):
    """Every object in a report."""
    if isinstance(node, dict):
        yield node
    for child in node.values() if isinstance(node, dict) else node if isinstance(node, list) else ():
        yield from objects(child)


class ReviewSchemaTests(unittest.TestCase):
    def setUp(self):
        self.validator = Draft202012Validator(SCHEMA)
        self.work = tempfile.TemporaryDirectory()
        self.addCleanup(self.work.cleanup)

    def run_review(self, *args):
        """Exit code, standard output and standard error."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = R.main(list(map(str, args)))
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def report(self, *args):
        code, out, _ = self.run_review(*args, "--format", "json-v1")
        report = json.loads(out)
        self.validator.validate(report)
        return code, report

    def file(self, name, content):
        path = Path(self.work.name) / name
        path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
        return path

    def test_reports_match_the_schema(self):
        Draft202012Validator.check_schema(SCHEMA)
        for name, (args, status, changes) in CASES.items():
            with self.subTest(name):
                code, report = self.report(*args)
                self.assertEqual(code, status)
                self.assertEqual(report["review"], "REVIEW" if status else "NO_RELAXATION_FOUND")
                self.assertIs(report["authorizes_deployment"], False)
                rows = report["findings"]
                self.assertEqual({case["change"] for row in rows for case in row["synthetic"]}, changes)
                self.assertEqual(rows[0]["recorded"] is not None, "--evidence" in args)

    def test_it_says_the_same_as_the_unversioned_output(self):
        for name, (args, status, _) in CASES.items():
            with self.subTest(name):
                code, out, _ = self.run_review(*args, "--json")
                self.assertEqual(code, status)
                plain = json.loads(out)
                rows = plain.get("endpoints", [plain])
                _, report = self.report(*args)
                self.assertEqual(len(rows), len(report["findings"]))
                for row, found in zip(rows, report["findings"]):
                    old = [*row.get("examples", {}).values(), *row.get("response_examples", [])]
                    new = list(found["synthetic"])
                    if "observed" in row:
                        old.append(row["observed"])
                        new.append(found["recorded"])
                        self.assertEqual(found["recorded"]["check"], row.get("check"))
                    self.assertEqual(found["review"], row.get("review"))
                    self.assertEqual(len(new), len(old))
                    for a, b in zip(old, new):
                        self.assertEqual(a["change"], b["change"])
                        for side in ("base", "proposed"):
                            self.assertEqual({"groups": []} | a[side], b[side])
                        self.assertEqual(a["single_restorations_that_block_this_example"], b["restorations"])

    def test_a_sequence_describes_every_request(self):
        base, head = (self.file(f"{n}.yml", f"port: 1\nendpoints:\n  - {{route: /a, samples: {n}, min-pct: 100}}\n")
                      for n in (20, 19))
        _, report = self.report("gate", base, head)
        case, = (c for c in report["findings"][0]["synthetic"] if c["change"] == "NEWLY_ACCEPTED")
        self.assertEqual(sum(run["requests"] for run in case["runs"]), 20)
        self.assertEqual(case["failed_ranges"], [{"first": 20, "last": 20}])
        self.assertEqual([case[side]["failures"] for side in ("base", "proposed")], [1, 0])

    def test_the_schema_lists_every_field_and_requires_it(self):
        for name, (args, _, _) in CASES.items():
            _, report = self.report(*args)
            for i, node in enumerate(objects(report)):
                for field in (*node, "undocumented"):
                    changed = copy.deepcopy(report)
                    target = list(objects(changed))[i]
                    if field in target:
                        del target[field]
                    else:
                        target[field] = 1
                    with self.subTest(name, object=i, field=field):
                        self.assertFalse(self.validator.is_valid(changed))

    def test_a_missing_section_has_one_form(self):
        _, suite = self.report("gate", D / "suite.yml", D / "suite-change.yml")
        rows = {row["match"]: row for row in suite["findings"]}
        self.assertEqual(set(rows), {"MATCHED", "REMOVED", "ADDED"})
        self.assertEqual((rows["REMOVED"]["proposed_position"], rows["REMOVED"]["review"]), (None, "REVIEW"))
        self.assertEqual((rows["ADDED"]["base_position"], rows["ADDED"]["review"]), (None, None))
        for match in ("REMOVED", "ADDED"):
            self.assertEqual((rows[match]["recorded"], rows[match]["synthetic"]), (None, []))
            rows[match]["synthetic"] = [{}]
        self.assertFalse(self.validator.is_valid(suite))

    def test_the_committed_examples_are_real_output(self):
        for name, case in (("review-v1.json", "recorded disagreement"), ("suite-review-v1.json", "several endpoints")):
            with self.subTest(name):
                self.assertEqual(self.report(*CASES[case][0])[1], json.loads((D / name).read_text(encoding="utf-8")))

    def test_no_url_tag_or_configured_value_is_printed(self):
        lines = []
        for line in (D / "checkout.ndjson").read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            if row["type"] == "Point":
                row["data"]["tags"] |= {"url": "http://marker.invalid/marker?marker=1", "marker": "marker"}
            lines.append(json.dumps(row))
        evidence = self.file("marker.ndjson", "\n".join(lines))
        checks = {"require-key": "marker.key", "require-header": "X-Marker", "expect-content-type": "marker/marker"}
        old = [{"route": "/marker", **checks}, {"route": "/marker/gone"}, {"route": "/marker/same"}]
        new = [{"route": "/marker"}, {"route": "/marker/new"}, {"route": "/marker/same"}]
        suites = [self.file(f"marker-{i}.yml", {"port": 1, "endpoints": rows}) for i, rows in enumerate((old, new))]
        for args in (("k6", MAIN, PR, "--count", 20, "--evidence", evidence), ("gate", *suites), ("gate", *suites[::-1])):
            with self.subTest(args=args):
                code, report = self.report(*args)
                self.assertEqual(code, 1)
                self.assertTrue(report["findings"][0]["synthetic"])
                self.assertNotIn("marker", json.dumps(report).lower())

    def test_invalid_input_prints_no_report(self):
        broken = self.file("broken", "marker")
        for args in (("k6", MAIN, broken, "--count", 20), ("gate", D / "base.yml", broken), ("demo", "--json")):
            with self.subTest(args=args):
                code, out, err = self.run_review(*args, "--format", "json-v1")
                self.assertEqual((code, out), (2, ""))
                self.assertNotIn("marker", err)


if __name__ == "__main__":
    unittest.main()
