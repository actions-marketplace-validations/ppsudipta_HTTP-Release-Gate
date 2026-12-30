"""`review environments`: where the native policies of several environments differ."""

import contextlib
import copy
import io
import itertools
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from jsonschema import Draft202012Validator

from http_release_gate import environments as E
from http_release_gate import review as R
from http_release_gate import suite

ROOT = Path(__file__).resolve().parents[1]
D = ROOT / "examples" / "policy-review" / "environments"
EXAMPLE = {name: D / f"{name}.yml" for name in ("development", "staging", "production")}
SCHEMA = json.loads((ROOT / "docs/policy-environments-v1.schema.json").read_text(encoding="utf-8"))
OPEN, CLOSED = "OPEN_DIFFERENCES", "NO_OPEN_DIFFERENCES"


def entry(check, environment, value, name="a"):
    return {"id": name, "check": check, "environment": environment, "value": value, "reason": "HIDDEN"}


class PolicyEnvironmentTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name)

    def file(self, name, content):
        if isinstance(content, Path):
            return content
        path = self.tmp / f"{name}.yml"
        path.write_text(content if type(content) is str else json.dumps(content), encoding="utf-8")
        return path

    def run_review(self, *arguments):
        """Exit code, standard output and standard error."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = R.main([str(argument) for argument in arguments])
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def compare(self, policies, differences=None, *options):
        """A policy is a file, a whole policy, a list of endpoints or the settings of the one endpoint `a`."""
        selection = []
        for name, policy in policies.items():
            if type(policy) is dict and "endpoints" not in policy:
                policy = [{"name": "a", "route": "/"} | policy]
            if type(policy) is list:
                policy = {"port": 1, "endpoints": policy}
            selection.append(f"{name}={self.file('policy-' + name, policy)}")
        if differences is not None:
            if type(differences) is list:
                differences = {"version": 1, "differences": differences}
            options = ("--differences", self.file("differences", differences), *options)
        return self.run_review("environments", *selection, *options)

    def report(self, policies, differences=None):
        """The report, and its checks by endpoint and name."""
        code, out, _ = self.compare(policies, differences, "--format", "json-v1")
        report = json.loads(out)
        Draft202012Validator(SCHEMA).validate(report)
        self.assertEqual(code, {OPEN: 1, CLOSED: 0}[report["review"]])
        return report, {(e["id"], row["check"]): row for e in report["endpoints"] for row in e["checks"]}

    def test_the_example(self):
        with mock.patch("socket.socket", side_effect=AssertionError):
            report, rows = self.report(EXAMPLE, D / "differences.yml")
        self.assertEqual((report["review"], report["authorizes_deployment"]), (OPEN, False))
        found = {key: (row["result"], row["documented"], row["strictest"]) for key, row in rows.items()}
        self.assertEqual(
            found,
            {
                ("checkout", "route"): ("SAME", False, []),
                ("checkout", "max-p95-ms"): ("DIFFERENT", False, ["production"]),
                ("checkout", "max-p99-ms"): ("MISSING", False, ["development", "staging"]),
                ("search", "route"): ("SAME", False, []),
                ("search", "max-p95-ms"): ("DIFFERENT", True, ["staging", "production"]),
                ("search", "require-key"): ("DIFFERENT", False, []),
                ("search", "min-items"): ("INCOMPATIBLE", False, []),
            },
        )
        totals = {"checks": 7, "same": 2, "different": 3, "missing": 1, "incompatible": 1, "documented": 1}
        self.assertEqual(report["totals"], totals)
        # The documentation shows this output.
        _, text, _ = self.compare(EXAMPLE, D / "differences.yml")
        document = (ROOT / "docs/policy-review.md").read_text(encoding="utf-8")
        self.assertIn(text.removesuffix(f"\n\n{E.LIMITS}\n"), document)
        self.assertIn((D / "differences.yml").read_text(encoding="utf-8"), document)

    def test_every_setting_of_the_parser_is_compared(self):
        settings = set().union(*E.CHECKS.values())
        self.assertEqual(settings, suite._FIELDS - {"name"})
        self.assertEqual(sum(map(len, E.CHECKS.values())), len(settings))
        # A changed value of any of them is a finding, and an entry with that value documents it.
        items, scalar = {"require-key": "k", "expect-type": "array", "min-items": 1, "max-items": 5}, {"require-key": "k"}
        for check, base, setting, value in (
            ("route", {}, "route", "/other"),
            ("expect-status", {}, "expect-status", [200, 201]),
            ("error-budget", {}, "max-error-pct", 1.25),
            ("samples", {}, "samples", 21),
            ("timeout-ms", {}, "timeout-ms", 2001),
            ("max-p95-ms", {"max-p95-ms": 1}, "max-p95-ms", 2),
            ("max-p99-ms", {"max-p99-ms": 1}, "max-p99-ms", 2),
            ("expect-content-type", {"expect-content-type": "a/b"}, "expect-content-type", "a/c"),
            ("require-header", {"require-header": "X-A"}, "require-header", "X-B"),
            ("require-key", scalar, "require-key", "l"),
            ("expect-type", scalar | {"expect-type": "string"}, "expect-type", "null"),
            ("min-items", items, "min-items", 2),
            ("max-items", items, "max-items", 6),
            ("expect-json", scalar | {"expect-json": "1"}, "expect-json", "1.0"),
        ):
            with self.subTest(check):
                policies = {"x": base, "y": base | {setting: value}}
                report, rows = self.report(policies)
                self.assertEqual((report["review"], rows["a", check]["result"]), (OPEN, "DIFFERENT"))
                report, _ = self.report(policies, [entry(check, "y", value)])
                self.assertEqual((report["review"], report["unused_entries"]), (CLOSED, []))
                report, rows = self.report({"x": base, "y": base}, [entry(check, "y", value)])
                self.assertEqual((report["review"], report["unused_entries"]), (CLOSED, [1]))

    def test_what_means_the_same_is_the_same(self):
        for name, one, other in (
            ("a budget in either form", {"min-pct": 99}, {"max-error-pct": 1}),
            ("a default written down", {}, {"min-pct": 95, "samples": 20, "timeout-ms": 2000, "expect-status": 200}),
            ("the order of statuses", {"expect-status": [200, 204]}, {"expect-status": [204, 200, 200]}),
            ("the case of a header", {"require-header": "X-A"}, {"require-header": "x-a"}),
            ("a timeout for the whole policy", {"timeout-ms": 9},
             {"port": 1, "timeout-ms": 9, "endpoints": [{"name": "a", "route": "/"}]}),
        ):  # fmt: skip
            with self.subTest(name):
                report, _ = self.report({"x": one, "y": other})
                self.assertEqual((report["review"], report["totals"]["same"]), (CLOSED, report["totals"]["checks"]))
        _, rows = self.report({"x": {}, "y": {"max-error-pct": 1.25}})
        cells = [(cell["state"], cell["value"]) for cell in rows["a", "error-budget"]["values"]]
        self.assertEqual(cells, [("DEFAULT", 5), ("SET", 1.25)])
        self.assertNotIn(("a", "samples"), rows)
        whole = {"port": 1, "timeout-ms": 9, "endpoints": [{"name": "a", "route": "/"}]}
        _, rows = self.report({"x": {}, "y": whole})
        cells = [(cell["state"], cell["value"]) for cell in rows["a", "timeout-ms"]["values"]]
        self.assertEqual(cells, [("DEFAULT", 2000), ("SET", 9)])

    def test_the_strictest_limit(self):
        for check, setting, strict, loose in (
            ("error-budget", "min-pct", 99, 90),
            ("timeout-ms", "timeout-ms", 1, 2),
            ("max-p95-ms", "max-p95-ms", 1, 2),
            ("max-p99-ms", "max-p99-ms", 1, 2),
            ("min-items", "min-items", 2, 1),
            ("max-items", "max-items", 1, 2),
            ("expect-status", "expect-status", 200, [200, 204]),
        ):
            with self.subTest(check):
                key = {"require-key": "k"}
                policies = {"x": key | {setting: loose}, "y": key | {setting: strict}, "z": key | {setting: strict}}
                self.assertEqual(self.report(policies)[1]["a", check]["strictest"], ["y", "z"])
        for check, one, other in (("expect-status", 200, 204), ("samples", 10, 20)):
            _, rows = self.report({"x": {check: one}, "y": {check: other}})
            self.assertEqual((rows["a", check]["result"], rows["a", check]["strictest"]), ("DIFFERENT", []))

    def test_a_check_on_another_key(self):
        one, other = {"require-key": "k", "min-items": 1}, {"require-key": "l", "min-items": 1}
        policies = {"x": one, "y": other, "z": one}
        _, rows = self.report(policies)
        row = rows["a", "min-items"]
        self.assertEqual((row["result"], row["strictest"]), ("INCOMPATIBLE", []))
        self.assertEqual([cell["group"] for cell in row["values"]], [1, 2, 1])
        # An entry for the number says nothing about the key.
        report, _ = self.report(policies, [entry("min-items", "y", 1)])
        self.assertEqual((report["review"], report["totals"]["documented"]), (OPEN, 1))
        report, _ = self.report(policies, [entry("min-items", "y", 1), entry("require-key", "y", "l")])
        self.assertEqual(report["review"], CLOSED)
        # Missing in one environment, and on two keys in the others.
        policies = {"x": one, "y": other, "z": {}}
        report, rows = self.report(policies, [entry("min-items", "z", None)])
        row = rows["a", "min-items"]
        self.assertEqual((row["result"], row["strictest"], row["documented"]), ("MISSING", [], False))

    def test_an_endpoint_that_is_missing(self):
        endpoint = {"name": "a", "route": "/", "max-p95-ms": 1}
        other = {"name": "b", "route": "/b"}
        policies = {"x": [endpoint, other], "y": [other], "z": [other, endpoint | {"max-p95-ms": 2}]}
        report, rows = self.report(policies)
        self.assertEqual([row["check"] for row in report["endpoints"][0]["checks"]], ["endpoint", "route", "max-p95-ms"])
        row = rows["a", "max-p95-ms"]
        self.assertEqual((row["result"], [cell["state"] for cell in row["values"]]), ("DIFFERENT", ["SET", "NO_ENDPOINT", "SET"]))
        differences = [entry("endpoint", "y", None), entry("max-p95-ms", "z", 2)]
        self.assertEqual(self.report(policies, differences)[0]["review"], CLOSED)
        self.assertEqual(self.report(policies, differences[1:])[0]["review"], OPEN)
        # In one environment alone there is nothing else to compare.
        report, rows = self.report({"x": policies["x"], "y": [other]}, [entry("endpoint", "x", "present")])
        self.assertEqual((report["review"], list(rows)), (CLOSED, [("a", "endpoint"), ("b", "route")]))

    def test_an_entry_covers_one_value(self):
        policies = {"x": {"max-p95-ms": 800}, "y": {"max-p95-ms": 300}, "z": {"max-p95-ms": 200}}
        for differences, review, unused in (
            ([entry("max-p95-ms", "x", 800)], OPEN, []),
            ([entry("max-p95-ms", "x", 800), entry("max-p95-ms", "y", 300)], CLOSED, []),
            ([entry("max-p95-ms", "x", 8000), entry("max-p95-ms", "y", 300)], OPEN, [1]),
            ([entry("max-p95-ms", "x", None), entry("max-p95-ms", "y", 300)], OPEN, [1]),
            ([entry("max-p99-ms", "x", 800), entry("max-p95-ms", "other", 1), entry("route", "x", "/", "b")], OPEN, [1, 2, 3]),
        ):
            with self.subTest(differences):
                report, _ = self.report(policies, differences)
                self.assertEqual((report["review"], report["unused_entries"]), (review, unused))
        # Nothing is left to explain once the environments agree.
        equal = {name: {"max-p95-ms": 300} for name in ("x", "y")}
        self.assertEqual(self.report(equal, [entry("max-p95-ms", "x", 300)])[0]["unused_entries"], [1])
        absent = {"x": {}, "y": {"max-p95-ms": 300}}
        self.assertEqual(self.report(absent, [entry("max-p95-ms", "x", None)])[0]["review"], CLOSED)

    def test_no_order_hides_a_finding(self):
        def facts(rows):
            return {
                key: (
                    row["result"],
                    row["documented"],
                    row["entries"],
                    sorted(row["strictest"]),
                    {cell["environment"]: (cell["state"], cell["value"]) for cell in row["values"]},
                )
                for key, row in rows.items()
            }

        policies = {name: suite.read_yaml(str(path)) for name, path in EXAMPLE.items()}
        expected = facts(self.report(policies, D / "differences.yml")[1])
        for order in itertools.permutations(policies):
            for step in (1, -1):
                changed = {name: policies[name] | {"endpoints": policies[name]["endpoints"][::step]} for name in order}
                report, rows = self.report(changed, D / "differences.yml")
                self.assertEqual((report["environments"], facts(rows)), (list(order), expected))
                self.assertEqual(list(rows), list(expected))

    def test_invalid_input_has_no_report(self):
        good, one = {"max-p95-ms": 1}, entry("max-p95-ms", "x", 1)
        row = {"name": "a", "route": "/HIDDEN"}
        for name, policy in {
            "not YAML": "HIDDEN: [",
            "no name": [{"route": "/HIDDEN"}],
            "a name twice": [row, row | {"route": "/HIDDEN2"}],
            "a URL as name": [row | {"name": "https://HIDDEN/"}],
            "an unknown setting": [row | {"HIDDEN": 1}],
            "an invalid value": [row | {"max-p95-ms": "HIDDEN"}],
            "a key twice": "port: 1\nport: 1\nendpoints: [{name: a, route: /HIDDEN}]\n",
        }.items():
            with self.subTest(name):
                code, out, err = self.compare({"x": good, "y": policy})
                self.assertEqual((code, out), (2, ""))
                self.assertNotIn("HIDDEN", err)
        for name, differences in {
            "a list": "[]",
            "another version": {"version": 2, "differences": []},
            "another field": {"version": 1, "differences": [], "url": "HIDDEN"},
            "an entry twice": [one, one | {"value": 2}],
            "a field in an entry": [one | {"until": "HIDDEN"}],
            "no value": [{key: value for key, value in one.items() if key != "value"}],
            "an unknown check": [entry("min-pct", "x", 99)],
            "an invalid value": [entry("max-p95-ms", "x", "HIDDEN")],
            "an endpoint with a value": [entry("endpoint", "x", True)],
            "no reason": [one | {"reason": " "}],
            "a long reason": [one | {"reason": "r" * 201}],
            "too many": [entry("max-p95-ms", f"x{i}", 1) for i in range(201)],
        }.items():
            with self.subTest(differences=name):
                code, out, err = self.compare({"x": good, "y": good}, differences)
                self.assertEqual((code, out), (2, ""))
                self.assertNotIn("HIDDEN", err)
        file = self.file("good", {"port": 1, "endpoints": [row]})
        for selection in ([], [f"x={file}"], [file, file], [f"x={file}"] * 2, [f"x={file}", "y="], [f"x={file}", f"a/b={file}"],
                          [f"x{i}={file}" for i in range(11)]):  # fmt: skip
            with self.subTest(selection=len(selection)):
                self.assertEqual(self.run_review("environments", *selection)[:2], (2, ""))
        self.assertEqual(self.run_review("environments", *(f"x{i}={file}" for i in range(10)))[0], 0)
        for extra in (("--json",), ("--count", 20), ("--evidence", self.tmp), ("--group", "a=1")):
            self.assertEqual(self.compare({"x": good, "y": good}, None, *extra)[:2], (2, ""))
        for other in (("demo",), ("gate", file, file), ("coverage", file, file), ("history", file, file)):
            code, out, err = self.run_review(*other, "--differences", file)
            self.assertEqual((code, out), (2, ""))
            self.assertIn("--differences belongs to the mode environments", err)

    def test_text_and_summary(self):
        private = {
            "route": "/marker/1?token=marker",
            "require-header": "X-Marker",
            "require-key": "marker",
            "expect-json": '"marker"',
            "expect-content-type": "application/marker",
        }
        policies = {"x": private | {"max-error-pct": 1.5}, "y": {"samples": 7}}
        differences = [entry("samples", "y", 7) | {"reason": "marker"}, entry("route", "x", "/marker")]
        code, text, _ = self.compare(policies, differences)
        self.assertEqual(code, 1)
        self.assertRegex(text, r"(?m)^  error-budget +different +1\.5% +5% \(default\) +x$")
        self.assertRegex(text, r"(?m)^  samples +different, documented \(1\) +20 \(default\) +7 +-$")
        self.assertRegex(text, r"(?m)^  route +different +value 1 +value 2 +-$")
        self.assertRegex(text, r"(?m)^  require-header +missing +value 1 +absent +-$")
        self.assertIn("match nothing: 2.\n", text)
        _, page, _ = self.compare(policies, differences, "--markdown")
        self.assertIn("### Policy environments: open differences\n", page)
        self.assertIn("| `a` | error-budget | different | 1.5% | 5% (default) | x |", page)
        _, report, _ = self.compare(policies, differences, "--format", "json-v1")
        for output in (text, page, report):
            self.assertNotIn("marker", output.lower())
        _, page, _ = self.compare({"x": private, "y": private}, None, "--markdown")
        self.assertIn("### Policy environments: no open differences\n", page)
        self.assertNotIn("|---", page.replace(" ", ""))

    def test_the_schema_lists_every_field_and_requires_it(self):
        Draft202012Validator.check_schema(SCHEMA)
        self.assertEqual(SCHEMA["$defs"]["check"]["properties"]["check"]["enum"], ["endpoint", *E.CHECKS])
        validator = Draft202012Validator(SCHEMA)
        report, _ = self.report(EXAMPLE)
        check = ("endpoints", 0, "checks", 0)
        for path in ((), ("totals",), ("endpoints", 0), check, (*check, "values", 0)):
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


if __name__ == "__main__":
    unittest.main()
