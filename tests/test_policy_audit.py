"""`audit`: the record of a review, which has to follow from the files that it names."""

import contextlib
import copy
import hashlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from jsonschema import Draft202012Validator

from http_release_gate import audit as A
from http_release_gate.cli import VERSION, main

ROOT = Path(__file__).resolve().parents[1]
D = ROOT / "examples" / "policy-review"
SCHEMA = json.loads((ROOT / "docs/policy-audit-v1.schema.json").read_text(encoding="utf-8"))
MAIN, PR = D / "main.json", D / "pr.json"
RUN = ("--evidence", D / "checkout.ndjson", "--manifest", D / "checkout.manifest.json", "--check", "checkout-smoke")
HISTORY = ("--evidence", D / "history", "--check", "checkout-smoke", "--manifest")


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def call(*args):
    """Exit code, standard output and standard error."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = main([*map(str, args)])
        except SystemExit as exc:
            code = exc.code
    return code, out.getvalue(), err.getvalue()


def places(node, path=()):
    """The path of every value in a JSON document, containers included."""
    if path:
        yield path
    items = node.items() if type(node) is dict else enumerate(node) if type(node) is list else ()
    for key, value in items:
        yield from places(value, (*path, key))


def at(node, path):
    for key in path:
        node = node[key]
    return node


class PolicyAuditTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name)

    def file(self, name, content):
        path = self.tmp / name
        path.write_text(content if type(content) is str else json.dumps(content), encoding="utf-8")
        return path

    def review(self, mode, *args):
        """The file with the report of a review."""
        _, out, err = call("review", mode, *args, "--format", "json-v1")
        self.assertTrue(out, err)
        return self.file(f"{mode}.json", out)

    def record(self, *args):
        with mock.patch("socket.socket", side_effect=AssertionError):
            code, out, err = call("audit", *args, "--format", "json-v1")
        self.assertEqual((code, err), (0, ""))
        record = json.loads(out)
        Draft202012Validator(SCHEMA).validate(record)
        self.assertEqual((record["deployment"], record["authorizes_deployment"]), ("NOT_AUTHORIZED", False))
        return record

    def refused(self, *args):
        code, out, err = call("audit", *args, "--format", "json-v1")
        self.assertEqual((code, out), (2, ""))
        self.assertNotIn("HIDDEN", err)
        return err

    def recorded(self):
        return self.review("k6", MAIN, PR, "--count", 20, *RUN)

    def test_the_record_of_a_recorded_run(self):
        report = self.recorded()
        record = self.record(report, MAIN, PR, *RUN)
        self.assertEqual(record["tool"], {"name": "http-release-gate", "version": VERSION})
        self.assertEqual(
            record["sha256"],
            {
                "report": sha256(report),
                "base": sha256(MAIN),
                "proposed": sha256(PR),
                "manifest": sha256(D / "checkout.manifest.json"),
            },
        )
        self.assertEqual((record["report_format"], record["check"]), ("policy-review-v1", "checkout-smoke"))
        self.assertEqual(record["review"]["result"], "REVIEW")
        self.assertEqual(
            record["review"]["recorded"],
            {"newly_accepted": 1, "newly_blocked": 0, "same_decision": 0, "invalid": 0},
        )
        self.assertEqual(record["review"]["synthetic"], {"newly_accepted": 1, "newly_blocked": 1})
        self.assertEqual(
            record["evaluations"],
            [
                {
                    "release": None,
                    "evidence_sha256": sha256(D / "checkout.ndjson"),
                    "requests": 20,
                    "change": "NEWLY_ACCEPTED",
                    "base": {"decision": "BLOCK", "violated": ["p(99)<=400 ms"]},
                    "proposed": {"decision": "PASS", "violated": []},
                }
            ],
        )
        for policy, side in ((MAIN, "base"), (PR, "proposed")):
            _, out, _ = call("evaluate", policy, "--count", 20, *RUN, "--json")
            decision = {name: json.loads(out)[name] for name in ("decision", "violated")}
            self.assertEqual(record["evaluations"][0][side], decision)

    def test_a_review_without_a_recorded_run_has_no_evaluation(self):
        report = self.review("k6", MAIN, D / "keep-p99.json", "--count", 20)
        record = self.record(report, MAIN, D / "keep-p99.json", "--count", 20)
        self.assertEqual(record["review"]["result"], "NO_RELAXATION_FOUND")
        self.assertEqual((record["review"]["recorded"], record["evaluations"], record["check"]), (None, [], None))
        self.assertEqual(record["limitations"][:2], ["BOUNDED_SEARCH", "NO_RECORDED_RUN"])
        self.refused(report, MAIN, D / "keep-p99.json")

    def test_a_policy_without_a_limit_has_no_decision(self):
        empty = self.file("empty.json", {"thresholds": {}})
        record = self.record(self.review("k6", MAIN, empty, "--count", 20, *RUN), MAIN, empty, *RUN)
        self.assertEqual(record["evaluations"][0]["proposed"], {"decision": None, "violated": []})
        self.assertEqual(record["evaluations"][0]["base"]["decision"], "BLOCK")
        self.assertEqual(call("evaluate", empty, "--count", 20, *RUN)[0], 2)

    def test_a_history_keeps_its_invalid_runs_apart(self):
        options = (*HISTORY, D / "history" / "mixed-up.json")
        report = self.review("history", MAIN, PR, *options)
        record = self.record(report, MAIN, PR, *options)
        self.assertEqual((record["report_format"], record["review"]["result"]), ("policy-history-v1", "INCOMPLETE"))
        self.assertEqual(
            record["review"]["recorded"],
            {"newly_accepted": 1, "newly_blocked": 1, "same_decision": 1, "invalid": 1},
        )
        self.assertEqual((record["review"]["synthetic"], record["review"]["findings"]), (None, []))
        self.assertEqual(record["invalid_inputs"], [{"release": "2026-12-22", "problem": "hash_mismatch"}])
        self.assertEqual(
            [(row["release"], row["base"]["decision"], row["proposed"]["decision"]) for row in record["evaluations"]],
            [("2026-12-01", "BLOCK", "PASS"), ("2026-12-08", "PASS", "BLOCK"), ("2026-12-15", "PASS", "PASS")],
        )
        for row in record["evaluations"]:
            self.assertEqual(row["evidence_sha256"], sha256(D / "history" / f"{row['release']}.ndjson"))
        self.assertNotIn("BOUNDED_SEARCH", record["limitations"])
        self.refused(report, MAIN, PR, *HISTORY, D / "history" / "history.json")
        for extra in (("--count", 20), ("--group", "a=1")):
            self.refused(report, MAIN, PR, *options, *extra)

    def test_a_native_review_lists_its_endpoints(self):
        files = D / "suite.yml", D / "suite-change.yml"
        record = self.record(self.review("gate", *files), *files)
        rows = [tuple(row.values()) for row in record["review"]["findings"]]
        self.assertEqual(
            rows,
            [
                ("MATCHED", 1, 2, "REVIEW"),
                ("MATCHED", 2, 1, "NO_RELAXATION_FOUND"),
                ("REMOVED", 3, None, "REVIEW"),
                ("ADDED", None, 3, None),
            ],
        )
        self.assertEqual((record["review"]["engine"], record["evaluations"]), ("hrg", []))
        responses = D / "with-key.yml", D / "without-key.yml"
        record = self.record(self.review("gate", *responses), *responses)
        self.assertEqual(record["review"]["synthetic"], {"newly_accepted": 1, "newly_blocked": 0})

    def test_groups_are_repeated_too(self):
        files, groups = (D / "groups-main.json", D / "groups-pr.json"), ("--group", "checkout=20")
        report = self.review("k6", *files, "--count", 40, *groups)
        record = self.record(report, *files, "--count", 40, *groups)
        self.assertEqual(record["review"]["result"], "REVIEW")
        self.assertNotIn("checkout", json.dumps(record))
        self.refused(report, *files, "--count", 40, "--group", "checkout=19")
        self.refused(report, *files, "--count", 40)

    def test_every_change_of_a_report_is_refused(self):
        mixed_up = (*HISTORY, D / "history" / "mixed-up.json")
        suite = D / "suite.yml", D / "suite-change.yml"
        for report, args in (
            (self.recorded(), (MAIN, PR, *RUN)),
            (self.review("history", MAIN, PR, *mixed_up), (MAIN, PR, *mixed_up)),
            (self.review("gate", *suite), suite),
        ):
            original = json.loads(report.read_text(encoding="utf-8"))
            for path in places(original):
                value = at(original, path)
                # 0 == False and 1 == True in Python, and an empty list of findings is no list at all.
                others = [int(value)] if type(value) is bool else ["HIDDEN", None if value is not None else 0]
                for other in others:
                    changed = copy.deepcopy(original)
                    at(changed, path[:-1])[path[-1]] = other
                    with self.subTest(report=report.name, path=path, other=other):
                        self.refused(self.file("changed.json", changed), *args)
                changed = copy.deepcopy(original)
                del at(changed, path[:-1])[path[-1]]
                with self.subTest(report=report.name, removed=path):
                    self.refused(self.file("changed.json", changed), *args)
            self.refused(self.file("changed.json", original | {"HIDDEN": 1}), *args)
            # The layout of a report is no part of what it says.
            self.record(self.file("changed.json", json.dumps(original, sort_keys=True)), *args)

    def test_another_input_than_the_one_of_the_review_is_refused(self):
        report = self.recorded()
        manifest = json.loads((D / "checkout.manifest.json").read_text(encoding="utf-8"))
        other = D / "history" / "2026-12-01.ndjson"
        right = self.file("right.json", manifest | {"sha256": sha256(other)})
        renamed = self.file("renamed.json", manifest | {"check": "HIDDEN"})
        for name, args in {
            "the policies in the other order": (PR, MAIN, *RUN),
            "another policy": (MAIN, D / "keep-p99.json", *RUN),
            "no evidence": (MAIN, PR, "--count", 20),
            "another count": (MAIN, PR, *RUN, "--count", 19),
            "a group": (MAIN, PR, *RUN, "--group", "HIDDEN=1"),
            "evidence of another run": (MAIN, PR, "--evidence", other, *RUN[2:]),
            "another run with its manifest": (MAIN, PR, "--evidence", other, "--manifest", right, *RUN[4:]),
            "another check": (MAIN, PR, *RUN[:4], "--check", "HIDDEN"),
            "another check with its manifest": (MAIN, PR, *RUN[:2], "--manifest", renamed, "--check", "HIDDEN"),
            "evidence without a manifest": (MAIN, PR, *RUN[:2], "--count", 20),
            "a manifest without a check": (MAIN, PR, *RUN[:4]),
            "a missing file": (MAIN, self.tmp / "HIDDEN", *RUN),
            "a broken policy": (MAIN, self.file("broken.json", "HIDDEN"), *RUN),
        }.items():
            with self.subTest(name):
                self.refused(report, *args)
        # The review itself was of an unnamed run, so nobody compared the evidence with this manifest then.
        unnamed = self.review("k6", MAIN, PR, "--count", 20, *RUN[:2])
        self.assertIn("--manifest", self.refused(unnamed, MAIN, PR, *RUN))
        # A record without the name of a check would not say what was run.
        self.refused(unnamed, MAIN, PR, "--count", 20, *RUN[:2])
        suite = D / "suite.yml", D / "suite-change.yml"
        for extra in (("--count", 20), RUN, ("--group", "a=1")):
            self.refused(self.review("gate", *suite), *suite, *extra)

    def test_only_version_1_of_the_three_reports_is_read(self):
        original = json.loads(self.recorded().read_text(encoding="utf-8"))
        policy = (MAIN, *HISTORY, D / "history" / "history.json")
        reports = {
            "version 2": self.file("two.json", original | {"schema_version": 2}),
            "version true": self.file("true.json", original | {"schema_version": True}),
            "no version": self.file("none.json", {k: v for k, v in original.items() if k != "schema_version"}),
            "--json": self.file("plain.json", call("review", "k6", MAIN, PR, "--count", 20, "--json")[1]),
            "mutations": self.review("mutations", *policy),
            "a list": self.file("list.json", [original]),
            "a field twice": self.file("twice.json", '{"HIDDEN": 1, "HIDDEN": 1}'),
            "not JSON": self.file("text.json", "HIDDEN"),
        }
        for name, report in reports.items():
            with self.subTest(name):
                self.assertIn("no version 1 report", self.refused(report, MAIN, PR, *RUN))
        large = self.file("large.json", json.dumps(original) + " " * A.MAX_REPORT)
        self.refused(large, MAIN, PR, *RUN)

    def test_a_manifest_and_a_history_have_their_own_limits(self):
        report = self.recorded()
        manifest = RUN[3].read_text(encoding="utf-8")
        for size, accepted in ((4096, True), (4097, False)):
            args = (report, MAIN, PR, *RUN[:3], self.file("manifest.json", manifest.ljust(size)), *RUN[4:])
            self.assertEqual(call("audit", *args)[0], 0 if accepted else 2)
        history = (D / "history" / "history.json").read_text(encoding="utf-8")
        options = (*HISTORY, self.file("history-file.json", history.ljust(65536)))
        self.record(self.review("history", MAIN, PR, *options), MAIN, PR, *options)

    def test_supplied_values_are_copied_and_change_nothing_else(self):
        report = self.recorded()
        plain = self.record(report, MAIN, PR, *RUN)
        nothing = {"release": None, "revision": None, "run": None, "approval": None}
        self.assertEqual(plain["supplied"], {"verified": False} | nothing)
        given = {"release": "v1.2", "revision": "a" * 40, "run": "4711-1", "approval": "review-815"}
        options = [part for name, value in given.items() for part in (f"--{name}", value)]
        record = self.record(report, MAIN, PR, *RUN, *options)
        self.assertEqual(record["supplied"], {"verified": False} | given)
        self.assertEqual(record | {"supplied": None}, plain | {"supplied": None})
        for name in given:
            for value in ("", "https://HIDDEN", "HIDDEN me", "a" * 65, "HIDDEN\n"):
                with self.subTest(name=name, value=value):
                    self.refused(report, MAIN, PR, *RUN, f"--{name}={value}")
        for value in ("a" * 39, "A" * 40, "main"):
            self.refused(report, MAIN, PR, *RUN, "--revision", value)

    def test_the_same_inputs_give_the_same_bytes(self):
        report = self.recorded()
        for options in ((), ("--markdown",), ("--format", "json-v1")):
            results = {call("audit", report, MAIN, PR, *RUN, *options) for _ in range(2)}
            self.assertEqual({code for code, _, _ in results}, {0})
            self.assertEqual(len(results), 1)

    def test_nothing_private_is_in_a_record(self):
        policy = """port: 1
endpoints:
  - {name: MARKER-A, route: /marker, require-header: X-Marker, require-key: marker, max-p95-ms: 5}
  - {name: MARKER-B, route: /marker/b, expect-content-type: text/marker}
"""
        files = self.file("marker.yml", policy), self.file("marker-new.yml", policy.replace("5}", "7}"))
        report = self.review("gate", *files)
        self.assertIn("MARKER-A", report.read_text(encoding="utf-8"))
        for options in ((), ("--markdown",), ("--format", "json-v1")):
            code, out, _ = call("audit", report, *files, *options)
            self.assertEqual(code, 0)
            self.assertNotIn("marker", out.lower())
            self.assertNotIn(self.tmp.name, out)

    @unittest.skipIf(os.name == "nt", "needs /dev/fd")
    def test_each_file_is_read_once(self):
        # A pipe gives its bytes to one reader only, so a second read would hash or parse something else.
        report = self.recorded()
        plain = self.record(report, MAIN, PR, *RUN)
        reader, writer = os.pipe()
        self.addCleanup(os.close, reader)
        with os.fdopen(writer, "wb") as f:
            f.write(PR.read_bytes())
        self.assertEqual(self.record(report, MAIN, f"/dev/fd/{reader}", *RUN), plain)

    def test_the_documented_record_is_real(self):
        _, out, _ = call("audit", self.recorded(), MAIN, PR, *RUN, "--run", 4711, "--approval", "review-815")
        document = (ROOT / "docs/policy-review.md").read_text(encoding="utf-8")
        shown = document.partition("```text\nAUDIT RECORD\n")[2].partition("\n...\n```\n")[0]
        # Everything but the version, which the next release changes.
        lines = [line for line in out.splitlines() if not line.startswith("Tool ")]
        expected = ["AUDIT RECORD", *(line for line in shown.splitlines() if not line.startswith("Tool "))]
        self.assertGreater(len(expected), 20)
        self.assertEqual(lines[: len(expected)], expected)

    def test_text_and_summary(self):
        options = (*HISTORY, D / "history" / "mixed-up.json")
        args = (self.review("history", MAIN, PR, *options), MAIN, PR, *options, "--approval", "review-815")
        _, out, _ = call("audit", *args)
        self.assertIn("\nDeployment     NOT_AUTHORIZED\n", out)
        self.assertIn(f"\nproposed  {sha256(PR)}\n", out)
        self.assertRegex(out, r"\n2026-12-08 +20 +PASS +BLOCK: p\(95\)<=200 ms +[0-9a-f]{64}\n")
        self.assertRegex(out, r"\nSupplied, not verified\napproval +review-815\n")
        self.assertIn(A.LIMITATIONS["NO_DEPLOYMENT_DECISION"], out)
        _, page, _ = call("audit", *args, "--markdown")
        self.assertIn("| Recorded runs | 1 newly accepted, 1 newly blocked, 1 same decision, 1 invalid |", page)
        self.assertIn("| `2026-12-22` | the evidence has another hash than the manifest |", page)
        self.assertIn("| approval | `review-815` |", page)
        _, out, _ = call("audit", self.recorded(), MAIN, PR, *RUN)
        self.assertIn("\nSupplied, not verified\nnone\n", out)
        self.assertNotIn("Endpoints", out)
        suite = D / "suite.yml", D / "suite-change.yml"
        _, out, _ = call("audit", self.review("gate", *suite), *suite)
        self.assertIn("\nEndpoints      2 matched, 1 removed, 1 added\n", out)

    def test_the_schema_lists_every_field_and_requires_it(self):
        Draft202012Validator.check_schema(SCHEMA)
        validator = Draft202012Validator(SCHEMA)
        self.assertEqual(SCHEMA["properties"]["limitations"]["items"]["enum"], list(A.LIMITATIONS))
        self.assertEqual(
            SCHEMA["properties"]["invalid_inputs"]["items"]["properties"]["problem"]["enum"], list(A.PROBLEMS)
        )
        options = (*HISTORY, D / "history" / "mixed-up.json")
        suite = D / "suite.yml", D / "suite-change.yml"
        for record in (
            self.record(self.review("history", MAIN, PR, *options), MAIN, PR, *options),
            self.record(self.review("gate", *suite), *suite),
        ):
            for path in ((), *places(record)):
                node = at(record, path)
                for field in (*node, "undocumented") if type(node) is dict else ():
                    changed = copy.deepcopy(record)
                    target = at(changed, path)
                    if field in target:
                        del target[field]
                    else:
                        target[field] = 1
                    with self.subTest(path=path, field=field):
                        self.assertFalse(validator.is_valid(changed))


if __name__ == "__main__":
    unittest.main()
