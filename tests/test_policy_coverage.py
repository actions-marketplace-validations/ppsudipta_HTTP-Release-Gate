"""`review coverage`: what a native policy configures of an inventory, and the example workflow for it."""

import contextlib
import copy
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml
from jsonschema import Draft202012Validator

from http_release_gate import coverage as C
from http_release_gate import review as R
from http_release_gate import suite

ROOT = Path(__file__).resolve().parents[1]
D = ROOT / "examples" / "policy-review"
SCHEMA = json.loads((ROOT / "docs/policy-coverage-v1.schema.json").read_text(encoding="utf-8"))
WORKFLOW = yaml.safe_load((ROOT / "examples/github-policy-coverage.yml").read_text(encoding="utf-8"))


class PolicyCoverageTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name)

    def file(self, name, content):
        if isinstance(content, Path):
            return content
        path = self.tmp / name
        path.write_text(content if type(content) is str else json.dumps(content), encoding="utf-8")
        return path

    def compare(self, inventory, policy, *options):
        """Exit code, standard output and standard error."""
        if type(inventory) is dict:
            rows = [{"id": name, "requires": wanted} for name, wanted in inventory.items()]
            inventory = {"version": 1, "endpoints": rows}
        if type(policy) is list:
            policy = {"port": 1, "endpoints": policy}
        args = [self.file("inventory.yml", inventory), self.file("gate.yml", policy), *options]
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = R.main(["coverage", *map(str, args)])
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def report(self, inventory, policy):
        code, out, _ = self.compare(inventory, policy, "--format", "json-v1")
        report = json.loads(out)
        Draft202012Validator(SCHEMA).validate(report)
        return code, report

    def test_covered_partial_and_missing(self):
        with mock.patch("socket.socket", side_effect=AssertionError):
            code, report = self.report(D / "inventory.yml", D / "suite.yml")
        self.assertEqual((code, report["review"], report["authorizes_deployment"]), (1, "GAPS_FOUND", False))
        self.assertEqual(report["totals"], {"required": 6, "covered": 3, "missing": 3, "unsupported": 0})
        found = [(row["id"], row["status"], [r["result"] for r in row["requirements"]]) for row in report["endpoints"]]
        self.assertEqual(
            found,
            [
                ("checkout", "COVERED", ["COVERED", "COVERED"]),
                ("search", "PARTIAL", ["COVERED", "MISSING"]),
                ("payment", "MISSING", ["MISSING", "MISSING"]),
            ],
        )
        self.assertEqual(report["extra"], {"named": [], "unnamed": 1})

    def test_every_check_of_the_parser_can_be_required(self):
        checks = {
            "expect-status": 200,
            "expect-content-type": "application/json",
            "require-header": "X-A",
            "require-key": "a",
            "expect-type": "array",
            "min-items": 1,
            "max-items": 2,
            "max-p95-ms": 1,
            "max-p99-ms": 1,
            "min-pct": 95,
        }
        wanted = [name for name in C.SETTINGS if name != "expect-json"]
        code, report = self.report({"a": wanted}, [{"name": "a", "route": "/", **checks}])
        self.assertEqual((code, report["review"], report["totals"]["covered"]), (0, "COVERED", 10))
        other = {"require-key": "a", "expect-json": "1", "max-error-pct": 5}
        code, _ = self.report({"a": ["expect-json", "error-budget"]}, [{"name": "a", "route": "/", **other}])
        self.assertEqual(code, 0)
        # A new check of the parser has to reach the inventory too.
        settings = set().union(*C.SETTINGS.values())
        self.assertEqual(settings, suite._FIELDS - {"name", "route", "samples", "timeout-ms"})

    def test_a_default_is_not_configured(self):
        wanted = list(C.SETTINGS)
        code, report = self.report({"a": wanted}, [{"name": "a", "route": "/"}])
        self.assertEqual((code, report["totals"]["missing"]), (1, len(wanted)))
        self.assertEqual(report["endpoints"][0]["status"], "PARTIAL")

    def test_an_ambiguous_name_covers_nothing(self):
        row = {"name": "a", "max-p95-ms": 1}
        code, report = self.report({"a": ["max-p95-ms"]}, [row | {"route": "/1"}, row | {"route": "/2"}])
        self.assertEqual((code, report["endpoints"][0]["status"], report["totals"]["covered"]), (1, "AMBIGUOUS", 0))
        self.assertEqual(report["extra"], {"named": [], "unnamed": 0})

    def test_an_unsupported_requirement_stays_in_the_total(self):
        for name in ("rate-limit", "min-pct", "route"):
            with self.subTest(name):
                policy = [{"name": "a", "route": "/", "max-p95-ms": 1, "min-pct": 95}]
                code, report = self.report({"a": ["max-p95-ms", name]}, policy)
                self.assertEqual(code, 1)
                self.assertEqual(report["totals"], {"required": 2, "covered": 1, "missing": 0, "unsupported": 1})
                self.assertEqual(report["endpoints"][0]["status"], "PARTIAL")

    def test_the_order_of_the_policy_changes_nothing(self):
        rows = yaml.safe_load((D / "suite.yml").read_text(encoding="utf-8"))["endpoints"]
        rows += [{"name": "z", "route": "/z"}, {"name": "b", "route": "/b"}]
        for options in ((), ("--markdown",), ("--format", "json-v1")):
            results = {self.compare(D / "inventory.yml", order, *options) for order in (rows, rows[::-1])}
            self.assertEqual(len(results), 1)
        self.assertEqual(self.report(D / "inventory.yml", rows)[1]["extra"], {"named": ["b", "z"], "unnamed": 1})

    def test_invalid_input_has_no_report(self):
        good = {"id": "a", "requires": ["max-p95-ms"]}
        policy = [{"name": "a", "route": "/HIDDEN", "max-p95-ms": 1}]
        for name, inventory in {
            "not YAML": "HIDDEN: [",
            "a list": [good],
            "another version": {"version": 2, "endpoints": [good]},
            "another field": {"version": 1, "endpoints": [good], "url": "HIDDEN"},
            "no endpoints": {"version": 1, "endpoints": []},
            "too many endpoints": {f"a{i}": ["max-p95-ms"] for i in range(101)},
            "an id twice": {"version": 1, "endpoints": [good, good]},
            "a field in an entry": {"version": 1, "endpoints": [good | {"route": "/HIDDEN"}]},
            "a route as id": {"/HIDDEN": ["max-p95-ms"]},
            "no requirement": {"a": []},
            "a requirement twice": {"a": ["max-p95-ms", "max-p95-ms"]},
            "too many requirements": {"a": [f"r{i}" for i in range(21)]},
            "a value as requirement": {"a": ["https://HIDDEN/"]},
        }.items():
            with self.subTest(name):
                code, out, err = self.compare(inventory, policy)
                self.assertEqual((code, out), (2, ""))
                self.assertNotIn("HIDDEN", err)
        for broken in ("HIDDEN", [], [{"route": "HIDDEN"}], [{"route": "/", "max-p95-ms": "HIDDEN"}]):
            with self.subTest(policy=broken):
                code, out, err = self.compare({"a": ["max-p95-ms"]}, broken)
                self.assertEqual((code, out), (2, ""))
                self.assertNotIn("HIDDEN", err)
        self.assertEqual(self.compare({f"a{i}": ["max-p95-ms"] for i in range(100)}, policy)[0], 1)
        for extra in (("--json",), ("--count", 20), ("--evidence", self.tmp), (self.tmp,)):
            self.assertEqual(self.compare({"a": ["max-p95-ms"]}, policy, *extra)[:2], (2, ""))

    def test_text_and_summary(self):
        policy = [
            {"name": "a|b", "route": "/marker/1", "require-key": "marker"},
            {"name": "a", "route": "/marker/2", "require-header": "X-Marker", "max-p95-ms": 7654321 // 7},
        ]
        inventory = {"a": ["require-header", "max-p99-ms", "rate-limit"]}
        code, out, _ = self.compare(inventory, policy)
        self.assertEqual(code, 1)
        self.assertIn("GAPS_FOUND | 1 of 3 required checks configured, 1 missing, 1 unsupported\n", out)
        self.assertIn("  UNSUPPORTED rate-limit\n", out)
        self.assertIn("does not have: a|b.", out)
        _, page, _ = self.compare(inventory, policy, "--markdown")
        self.assertIn("### Policy coverage: gaps found\n", page)
        self.assertIn("| `a` | partial | require-header | max-p99-ms | rate-limit |", page)
        _, report, _ = self.compare(inventory, policy, "--format", "json-v1")
        for text in (out, page, report):
            self.assertNotIn("marker", text.lower())
            self.assertNotIn(str(7654321 // 7), text)

    def test_the_schema_lists_every_field_and_requires_it(self):
        Draft202012Validator.check_schema(SCHEMA)
        validator = Draft202012Validator(SCHEMA)
        _, report = self.report(D / "inventory.yml", D / "suite.yml")
        for path in ((), ("totals",), ("extra",), ("endpoints", 0), ("endpoints", 0, "requirements", 0)):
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


@unittest.skipIf(os.name == "nt", "the job runs on Linux")
class CoverageWorkflowTests(unittest.TestCase):
    def job(self, base, proposed):
        """Exit code and job summary for two commits with these files."""
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            repo, command, summary = work / "repo", work / "http-release-gate", work / "job.md"
            repo.mkdir()
            command.write_text(f'#!/bin/sh\nexec "{sys.executable}" -m http_release_gate.cli "$@"\n')
            command.chmod(0o755)
            env = {
                "PATH": f"{work}:{os.environ['PATH']}",
                "PYTHONPATH": str(ROOT),
                "HOME": temp,
                "RUNNER_TEMP": temp,
                "GITHUB_STEP_SUMMARY": str(summary),
                "GIT_CONFIG_NOSYSTEM": "1",
            }

            def git(*args):
                identity = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
                run = subprocess.run(
                    ["git", *identity, *args], cwd=repo, env=env, check=True, capture_output=True, text=True
                )
                return run.stdout.strip()

            git("init", "-q")
            for name, files in (("BASE", base), ("PROPOSED", proposed)):
                for file, text in files.items():
                    (repo / file).write_text(text, encoding="utf-8")
                git("add", "-A")
                git("commit", "-q", "--allow-empty", "-m", "policy")
                env[name] = git("rev-parse", "HEAD")
            script = WORKFLOW["jobs"]["policy-coverage"]["steps"][-1]["run"]
            run = subprocess.run(["bash", "-e", "-c", script], check=False, cwd=repo, env=env, capture_output=True)
            return run.returncode, summary.read_text(encoding="utf-8") if summary.exists() else ""

    def test_exit_codes_and_summaries(self):
        inventory = "version: 1\nendpoints:\n  - {id: a, requires: [max-p95-ms]}\n"
        full = "port: 1\nendpoints:\n  - {name: a, route: /, max-p95-ms: 5}\n"
        less = "port: 1\nendpoints:\n  - {name: a, route: /}\n"
        shorter = "version: 1\nendpoints:\n  - {id: a, requires: [require-key]}\n"
        base = {"inventory.yml": inventory, "gate.yml": full}
        for name, proposed, code, text in (
            ("covered", {}, 0, "### Policy coverage: covered\n"),
            ("a check removed", {"gate.yml": less}, 1, "### Policy coverage: gaps found\n"),
            ("its own inventory", {"inventory.yml": shorter}, 0, "### Policy coverage: covered\n"),
            ("an invalid policy", {"gate.yml": "HIDDEN"}, 2, "### Policy coverage: not possible."),
        ):
            with self.subTest(name):
                status, summary = self.job(base, proposed)
                self.assertEqual(status, code)
                self.assertIn(text, summary)
                self.assertNotIn("HIDDEN", summary)
        self.assertEqual(self.job({"gate.yml": full}, {"inventory.yml": inventory}), (2, ""))

    def test_the_workflow_can_only_read(self):
        self.assertEqual(WORKFLOW["permissions"], {"contents": "read"})
        self.assertNotIn("permissions", WORKFLOW["jobs"]["policy-coverage"])


if __name__ == "__main__":
    unittest.main()
