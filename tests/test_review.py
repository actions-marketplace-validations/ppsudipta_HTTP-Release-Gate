import contextlib
import hashlib
import io
import json
import tempfile
import unittest
import unittest.mock
from itertools import product
from pathlib import Path

from http_release_gate import review as R

D = Path(__file__).resolve().parents[1] / "examples" / "policy-review"
MEASURED = D / "checkout.ndjson"
CHECKS = {
    "expect-status": 200,
    "expect-content-type": "application/json",
    "require-header": "X-Private-Name",
    "require-key": "data.private_key",
}


def rules(name):
    return R.k6(R.read_config(D / (name + ".json")), 20)


def duration(*strings):
    return R.k6({"thresholds": {R.DURATION: list(strings)}}, 20)


def native_pair(base, head):
    """The two policies of files with one endpoint each."""
    ((_, policies),) = R.native_suite(base, head)
    return policies


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.old = rules("main")
        self.new = rules("pr")
        self.work = tempfile.TemporaryDirectory()
        self.addCleanup(self.work.cleanup)
        self.tmp = Path(self.work.name) / "evidence"

    def test_recorded(self):
        result = R.review(self.old, self.new, MEASURED)
        self.assertEqual(result["review"], "REVIEW")
        o = result["observed"]
        self.assertEqual(o["change"], "NEWLY_ACCEPTED")
        self.assertEqual(o["base"]["violated"], ["p(99)<=400 ms"])
        self.assertAlmostEqual(o["base"]["p95_ms"], 151.8050374)
        self.assertAlmostEqual(o["base"]["p99_ms"], 751.04874908)
        self.assertEqual(o["base"]["failures"], 0)

    def test_reverse_and_forward_examples(self):
        result = R.review(self.old, self.new)
        self.assertNotIn("observed", result)
        self.assertEqual(set(result["examples"]), {"NEWLY_ACCEPTED", "NEWLY_BLOCKED"})
        for change, row in result["examples"].items():
            data = [x for x, count in row["runs"] for _ in range(count)]
            self.assertEqual(len(data), 20)
            self.assertEqual(R.pair(self.old, self.new, data, row["failed_prefix"])["change"], change)

    def test_control(self):
        result = R.review(self.old, rules("keep-p99"), MEASURED)
        self.assertEqual(result["review"], "NO_RELAXATION_FOUND")
        self.assertEqual(result["observed"]["proposed"]["decision"], "BLOCK")

    def test_restoration(self):
        obs = R.review(self.old, self.new, MEASURED)["observed"]
        self.assertEqual(obs["single_restorations_that_block_this_example"], ["p(99)<=400 ms"])
        alt = R.review(self.old, rules("keep-p99"), MEASURED)["observed"]
        self.assertEqual(alt["single_restorations_that_block_this_example"], [])

    def test_one_count_change(self):
        examples = R.review(R.Policy("hrg", 19, (), 95), R.Policy("hrg", 20, (), 95))["examples"]
        self.assertEqual(examples["NEWLY_ACCEPTED"]["single_restorations_that_block_this_example"], ["samples 19"])

    def test_fewer_samples_hide_a_late_failure(self):
        old, new = R.Policy("hrg", 20, (), 100), R.Policy("hrg", 19, (), 100)
        result = R.review(old, new)
        self.assertEqual(result["review"], "REVIEW")
        row = result["examples"]["NEWLY_ACCEPTED"]
        self.assertEqual((row["base"]["failures"], row["proposed"]["failures"]), (1, 0))
        self.assertEqual(row["single_restorations_that_block_this_example"], ["samples 20"])
        self.assertEqual((row["failed_ranges"], row["failed_prefix"]), ([[20, 20]], 0))
        self.assertEqual(row["sequence"], "20 × 100 ms, last 1 failed")
        for control in (old, R.Policy("hrg", 21, (), 100)):
            self.assertEqual(R.review(old, control)["review"], "NO_RELAXATION_FOUND")

    def test_fewer_samples_hide_a_late_slow_response(self):
        p99 = (R.Rule("p(99)", "<=", 200),)
        old, new = R.Policy("hrg", 20, p99, 0), R.Policy("hrg", 19, p99, 0)
        row = R.pair(old, new, [100] * 19 + [500], 0)
        self.assertEqual(row["change"], "NEWLY_ACCEPTED")
        self.assertEqual(row["single_restorations_that_block_this_example"], ["samples 20"])
        result = R.review(old, new)
        self.assertEqual(result["review"], "REVIEW")
        row = result["examples"]["NEWLY_ACCEPTED"]
        self.assertEqual(row["runs"], [[100, 19], [201, 1]])
        self.assertEqual(row["failed_ranges"], [])
        self.assertEqual(row["single_restorations_that_block_this_example"], ["samples 20"])
        for control in (old, R.Policy("hrg", 20, (R.Rule("p(99)", "<=", 150),), 0), R.Policy("hrg", 21, p99, 0)):
            self.assertEqual(R.review(old, control)["review"], "NO_RELAXATION_FOUND")

    def test_finds_every_change_of_a_success_limit(self):
        # Every order of up to five failures, counted here without the search and its verdict.
        for a, b, x, y in product(range(1, 6), range(1, 6), (0, 50, 80, 100), (0, 50, 80, 100)):
            expected = set()
            for failed in product((0, 1), repeat=max(a, b)):
                was, now = (100 * (n - sum(failed[:n])) >= limit * n for n, limit in ((a, x), (b, y)))
                if was != now:
                    expected.add("NEWLY_ACCEPTED" if now else "NEWLY_BLOCKED")
            with self.subTest(samples=(a, b), limits=(x, y)):
                examples = R.review(R.Policy("hrg", a, (), x), R.Policy("hrg", b, (), y))["examples"]
                self.assertEqual(set(examples), expected)

    def test_exit_status_of_a_sample_reduction(self):
        base, head = self.tmp.with_suffix(".base.yml"), self.tmp.with_suffix(".head.yml")
        for path, samples in ((base, 20), (head, 19)):
            path.write_text(f"port: 8001\nendpoints:\n - route: /checkout\n   samples: {samples}\n   min-pct: 100\n")
        for policies, code in (((base, head), 1), ((base, base), 0)):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(R.main(["gate", *map(str, policies)]), code)
            self.assertEqual("last 1 failed" in out.getvalue(), bool(code))

    def test_same(self):
        self.assertEqual(R.review(self.new, self.new)["examples"], {})

    def test_comparison_boundaries(self):
        a, b = duration("p(95)<200"), duration("p(95)<=200")
        self.assertEqual(R.pair(a, b, [200] * 20, 0)["change"], "NEWLY_ACCEPTED")
        self.assertIn("NEWLY_ACCEPTED", R.review(a, b)["examples"])

    def test_rate_equality(self):
        a, b = [R.k6({"thresholds": {R.FAILED: [q]}}, 20) for q in ("rate<0.05", "rate<=0.05")]
        self.assertEqual(R.pair(a, b, [1] * 20, 1)["change"], "NEWLY_ACCEPTED")
        self.assertEqual(R.review(a, b)["examples"]["NEWLY_ACCEPTED"]["failed_prefix"], 1)

    def test_percentiles_differ(self):
        vals = [100] * 19 + [900]
        self.assertEqual(R.percentile(vals, 95, "hrg"), 100)
        self.assertAlmostEqual(R.percentile(vals, 95, "k6"), 140)

    def test_incomplete_duplicate_or_oversize(self):
        lines = MEASURED.read_bytes().splitlines(keepends=True)
        for raw in [
            b"".join(lines[:-1]),
            b"".join(lines + [lines[1]]),
            b" " * 65537,
            b"".join(lines[:-2] + [lines[1], lines[-1]]),
            b"".join(lines) + b'{"type":',
        ]:
            self.tmp.write_bytes(raw)
            with self.assertRaises(ValueError):
                R.observations(self.tmp, 20)

    def test_point_pair_consistency(self):
        self.tmp.write_text(MEASURED.read_text().replace('"tags":{}', '"tags":{"private":"HIDDEN"}', 1))
        with self.assertRaises(ValueError):
            R.observations(self.tmp, 20)

    def test_cleans_errors(self):
        self.tmp.write_text('{"sensitive":"HIDDEN","sensitive":"HIDDEN"}')
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf), self.assertRaises(SystemExit) as ex:
            R.main(
                [
                    "k6",
                    str(D / "main.json"),
                    str(D / "pr.json"),
                    "--count",
                    "20",
                    "--evidence",
                    str(self.tmp),
                ]
            )
        self.assertEqual(ex.exception.code, 2)
        self.assertNotIn("HIDDEN", buf.getvalue())

    def test_no_tag_values_in_report(self):
        self.tmp.write_text(MEASURED.read_text().replace('"tags":{}', '"tags":{"url":"HIDDEN"}'))
        self.assertNotIn("HIDDEN", json.dumps(R.review(self.old, self.new, self.tmp)))

    def test_strict_numbers_and_scope(self):
        for expr in ["p(90)<500", "p(95)>3", "p(95)<NaN", "avg<100", "rate<1"]:
            with self.assertRaises(ValueError):
                duration(expr)
        for content in [b'{"x":NaN}', b'{"x":1e999}', b'{"x":1,"x":2}']:
            with self.assertRaises(ValueError):
                R.decode(content)
        for cfg in [{"thresholds": {"checks": ["rate>0.95"]}}, {"thresholds": {}, "stages": []}]:
            with self.assertRaises(ValueError):
                R.k6(cfg, 20)

    def test_exit_status(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(R.main(["demo"]), 1)
            self.assertEqual(R.main(["k6", str(D / "main.json"), str(D / "keep-p99.json"), "--count", "20"]), 0)

    def test_input_count(self):
        for n in (0, 10001, 1.5, True):
            with self.assertRaises(ValueError):
                R.k6({"thresholds": {}}, n)
        with self.assertRaises(ValueError):
            R.observations(MEASURED, 21)

    def test_evaluate_with_junit(self):
        import xml.etree.ElementTree as ET

        from http_release_gate.cli import main

        self.tmp.write_text(MEASURED.read_text().replace('"tags":{}', '"tags":{"url":"HIDDEN"}'))
        for name, code in (("main", 1), ("pr", 0)):
            path = self.tmp.with_suffix(f".{name}.xml")
            args = [
                "evaluate",
                str(D / (name + ".json")),
                "--count",
                "20",
                "--evidence",
                str(self.tmp),
                "--json",
                "--junit",
                str(path),
            ]
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(main(args), code)
            self.assertNotIn("HIDDEN", buf.getvalue() + path.read_text())
            self.assertEqual(json.loads(buf.getvalue())["decision"], "BLOCK" if code else "PASS")
            self.assertEqual(len(ET.parse(path).findall("testcase/failure")), code)
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
                main(args)
            self.assertEqual(exc.exception.code, 2)

    def test_invalid_evaluation(self):
        self.tmp.write_text('{"thresholds":{}}')
        for policy, n in ((self.tmp, 20), (D / "main.json", 19), (D / "main.json", 21)):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
                R.evaluate([str(policy), "--count", str(n), "--evidence", str(MEASURED)])
            self.assertEqual(exc.exception.code, 2)

    def test_native_policy(self):
        base, head = native_pair(D / "base.yml", D / "change.yml")
        self.assertEqual(R.review(base, head)["review"], "REVIEW")
        self.tmp.write_text("port: 8001\nendpoints:\n - route: /checkout\n   max-error-pct: 10\n   max-p99-ms: 400\n")
        old, new = native_pair(self.tmp, D / "change.yml")
        self.assertEqual(R.pair(old, new, [100] * 19 + [900], 0)["change"], "NEWLY_ACCEPTED")
        self.assertEqual(R.pair(old, new, [100] * 20, 2)["change"], "NEWLY_BLOCKED")
        self.tmp.write_text(self.tmp.read_text().replace("/checkout", "/other"))
        with self.assertRaises(ValueError):
            native_pair(self.tmp, D / "change.yml")

    def review_checks(self, base, proposed):
        """Review two policies that differ in these response checks alone."""
        loaded = []
        for checks in (base, proposed):
            self.tmp.write_text(json.dumps({"port": 8001, "endpoints": [{"route": "/health", **checks}]}))
            loaded.append(self.tmp.read_text())
        other = self.tmp.with_name("proposed.yml")
        self.tmp.write_text(loaded[0])
        other.write_text(loaded[1])
        return R.review(*native_pair(self.tmp, other))

    def test_each_weakened_response_check_has_its_own_example(self):
        weaker = {"expect-status": [200, 302], "expect-content-type": None, "require-header": None, "require-key": None}
        outcomes = {
            "expect-status": "http_302",
            "expect-content-type": "content_type_mismatch",
            "require-header": "missing_header",
            "require-key": "missing_key",
        }
        for name, outcome in outcomes.items():
            with self.subTest(check=name):
                proposed = {k: v for k, v in {**CHECKS, name: weaker[name]}.items() if v is not None}
                result = self.review_checks(CHECKS, proposed)
                self.assertEqual((result["review"], result["examples"]), ("REVIEW", {}))
                (row,) = result["response_examples"]
                self.assertEqual((row["check"], row["change"]), (name, "NEWLY_ACCEPTED"))
                self.assertEqual(row["status"], 302 if name == "expect-status" else 200)
                self.assertEqual((row["base"]["outcome"], row["proposed"]["outcome"]), (outcome, "ok"))
                self.assertEqual((row["base"]["failures"], row["proposed"]["failures"]), (20, 0))
                self.assertEqual(row["single_restorations_that_block_this_example"], [name])
                self.assertNotIn("private", json.dumps(result).lower())

                # The same edit the other way round is stricter.
                result = self.review_checks(proposed, CHECKS)
                self.assertEqual(result["review"], "NO_RELAXATION_FOUND")
                self.assertEqual([r["change"] for r in result["response_examples"]], ["NEWLY_BLOCKED"])

    def test_all_response_checks_removed_at_once(self):
        result = self.review_checks(CHECKS, {})
        found = {r["check"]: r["single_restorations_that_block_this_example"] for r in result["response_examples"]}
        names = ("expect-content-type", "require-header", "require-key")
        self.assertEqual(found, {name: [name] for name in names})

    def test_a_replaced_response_check_changes_both_ways(self):
        for name, value in (
            ("expect-status", 201),
            ("expect-content-type", "text/plain"),
            ("require-header", "X-Other"),
            ("require-key", "other"),
        ):
            with self.subTest(check=name):
                rows = self.review_checks(CHECKS, {**CHECKS, name: value})["response_examples"]
                self.assertEqual([r["change"] for r in rows], ["NEWLY_ACCEPTED", "NEWLY_BLOCKED"])

    def test_a_required_content_type_header(self):
        rows = self.review_checks({"require-header": "Content-Type"}, {})["response_examples"]
        self.assertEqual([r["base"]["outcome"] for r in rows], ["missing_header"])
        both = {"require-header": "content-type", "expect-content-type": "application/json"}
        rows = self.review_checks(both, {"require-header": "content-type"})["response_examples"]
        self.assertEqual([r["base"]["outcome"] for r in rows], ["content_type_mismatch"])

    def test_equal_or_nested_response_checks_are_no_relaxation(self):
        for base, proposed in (
            (CHECKS, CHECKS),
            ({"expect-status": [200, 204]}, {"expect-status": [204, 200]}),
            ({"require-header": "ETag"}, {"require-header": "etag"}),
            ({"require-key": "data"}, {"require-key": "data.id"}),
        ):
            with self.subTest(base=base, proposed=proposed):
                self.assertEqual(self.review_checks(base, proposed)["review"], "NO_RELAXATION_FOUND")

    def test_an_exact_value_is_unsupported(self):
        for extra in ({"expect-json": "true"}, {"expect-json": '"up"', "expect-type": "string"}):
            for proposed in ({}, extra):
                with self.subTest(extra=extra, proposed=proposed), self.assertRaises(ValueError):
                    self.review_checks({"require-key": "a", **extra}, {"require-key": "a", **proposed})

    def test_each_weakened_length_has_its_own_example(self):
        products = {"require-key": "private.items", "expect-type": "array", "min-items": 1, "max-items": 3}
        for name, value in (("min-items", None), ("min-items", 0), ("max-items", None), ("max-items", 4)):
            with self.subTest(check=name, value=value):
                proposed = {k: v for k, v in {**products, name: value}.items() if v is not None}
                result = self.review_checks(products, proposed)
                self.assertEqual((result["review"], result["examples"]), ("REVIEW", {}))
                (row,) = result["response_examples"]
                self.assertEqual((row["check"], row["change"], row["status"]), (name, "NEWLY_ACCEPTED", 200))
                self.assertEqual((row["base"]["outcome"], row["proposed"]["outcome"]), ("items_out_of_range", "ok"))
                self.assertEqual(row["single_restorations_that_block_this_example"], [name])
                self.assertNotIn("private", json.dumps(result))

                # The same edit the other way round is stricter.
                result = self.review_checks(proposed, products)
                self.assertEqual(result["review"], "NO_RELAXATION_FOUND")
                self.assertEqual([r["change"] for r in result["response_examples"]], ["NEWLY_BLOCKED"])

    def test_a_removed_type(self):
        for kind in ("string", "integer", "number", "boolean", "null", "object", "array"):
            with self.subTest(type=kind):
                result = self.review_checks({"require-key": "a", "expect-type": kind}, {"require-key": "a"})
                (row,) = result["response_examples"]
                self.assertEqual((row["base"]["outcome"], row["proposed"]["outcome"]), ("type_mismatch", "ok"))
                self.assertEqual(row["single_restorations_that_block_this_example"], ["expect-type"])

    def test_the_made_up_value_is_just_outside_the_old_limit(self):
        def sent(base, proposed, name):
            checks = [{**R.CHECKS, "require-key": "data.items", **c} for c in (base, proposed)]
            return next(R.near_misses(*checks, name))[2]

        for base, proposed, name, value in (
            ({"min-items": 1}, {}, "min-items", "[]"),
            ({"min-items": 3}, {"min-items": 2}, "min-items", "[0,0]"),
            ({"max-items": 2}, {"max-items": 5}, "max-items", "[0,0,0]"),
            ({"min-items": 1, "max-items": 2}, {}, "max-items", "[0,0,0]"),
            ({"expect-type": "integer"}, {"expect-type": "number"}, "expect-type", "1.5"),
            ({"expect-type": "integer"}, {}, "expect-type", '"synthetic"'),
        ):
            with self.subTest(base=base, proposed=proposed):
                self.assertEqual(sent(base, proposed, name), f'{{"data":{{"items":{value}}}}}')

    def test_every_change_of_a_type_or_length_is_found(self):
        """The review of each pair of policies against the live check on every value of a list."""
        shapes = [{"expect-type": kind} for kind in ("string", "integer", "number", "boolean", "null", "object")]
        for low in (None, 0, 1, 3):
            for high in (None, 0, 2, 4):
                if low is None or high is None or low <= high:
                    shapes += [{"min-items": low, "max-items": high, "expect-type": kind} for kind in (None, "array")]
        values = ["text", 1, 1.5, True, None, {}, *([0] * size for size in range(7))]
        policies = []
        for shape in shapes:
            checks = {**R.CHECKS, "require-key": "a", **shape}
            accepted = {i for i, v in enumerate(values) if R.outcome(checks, (200, {}, json.dumps({"a": v}))) == "ok"}
            policies.append((R.Policy("hrg", 20, (), 95, checks), accepted))
        for before, old in policies:
            for after, new in policies:
                expected = {"NEWLY_ACCEPTED"} if new - old else set()
                expected |= {"NEWLY_BLOCKED"} if old - new else set()
                found = {row["change"] for row in R.response_examples(before, after)}
                self.assertEqual(found, expected, (before.checks, after.checks))

    def test_only_a_valid_restoration_is_suggested(self):
        for base, proposed, restorations in (
            # At least 5 items would contradict at most 3, and a length the type string.
            ({"min-items": 5, "max-items": 10}, {"min-items": 1, "max-items": 3}, {"min-items": []}),
            ({"min-items": 1}, {"expect-type": "string"}, {"min-items": []}),
            (
                {"min-items": 1, "expect-type": "array"},
                {"expect-type": "string"},
                {"expect-type": ["expect-type"], "min-items": ["expect-type"]},
            ),
        ):
            with self.subTest(base=base, proposed=proposed):
                result = self.review_checks({"require-key": "a", **base}, {"require-key": "a", **proposed})
                rows = [r for r in result["response_examples"] if r["change"] == "NEWLY_ACCEPTED"]
                found = {r["check"]: r["single_restorations_that_block_this_example"] for r in rows}
                self.assertEqual(found, restorations)

    def test_types_and_lengths_of_different_keys(self):
        def newly_accepted(base, proposed):
            rows = self.review_checks(base, proposed)["response_examples"]
            return [(r["check"], r["base"]["outcome"]) for r in rows if r["change"] == "NEWLY_ACCEPTED"]

        items = {"require-key": "data.items", "expect-type": "array"}
        total = {"require-key": "data.total", "expect-type": "integer"}
        expected = [("require-key", "missing_key"), ("expect-type", "type_mismatch")]
        self.assertEqual(newly_accepted(items, total), expected)
        # What has `data.items` has an object at `data`: always the type of the first policy, never that of the second.
        self.assertEqual(newly_accepted({"require-key": "data", "expect-type": "object"}, items), [])
        self.assertIn(("require-key", "not_an_array"), newly_accepted({"require-key": "data", "min-items": 1}, items))

    def test_a_length_that_no_live_check_can_read(self):
        def limits(low, high):
            return {"require-key": "a", "min-items": low, "max-items": high}

        with unittest.mock.patch.object(R, "Canned", wraps=R.Canned) as canned:
            result = self.review_checks(limits(1, 40_000), limits(1, 10**15))
            self.assertEqual(result["review"], "NO_RELAXATION_FOUND")
            result = self.review_checks(limits(32_000, 10**15), limits(31_000, 10**15))
            self.assertEqual(result["review"], "REVIEW")
        self.assertLess(max(len(call.args[2]) for call in canned.call_args_list), 65_600)

    def test_an_invalid_type_or_length_is_refused(self):
        for checks in (
            {"min-items": 1},
            {"expect-type": "array"},
            {"require-key": "a", "min-items": 3, "max-items": 2},
            {"require-key": "a", "min-items": 1, "expect-type": "string"},
            {"require-key": "a", "expect-type": "list"},
            {"require-key": "a", "max-items": -1},
        ):
            with self.subTest(checks=checks), self.assertRaises(ValueError):
                self.review_checks({"require-key": "a"}, checks)

    def test_response_checks_from_the_command_line(self):
        for files, status, text in (
            (("with-key.yml", "without-key.yml"), 1, "Restore only require-key"),
            (("without-key.yml", "with-key.yml"), 0, "NEWLY_BLOCKED | require-key"),
            (("with-key.yml", "with-key.yml"), 0, "NO_RELAXATION_FOUND"),
            (("list.yml", "list-change.yml"), 1, "Restore only min-items"),
            (("list-change.yml", "list.yml"), 0, "NEWLY_BLOCKED | min-items"),
        ):
            out = io.StringIO()
            with contextlib.redirect_stdout(out), unittest.mock.patch("socket.socket", side_effect=AssertionError):
                self.assertEqual(R.main(["gate", *(str(D / f) for f in files)]), status)
            self.assertIn(text, out.getvalue())

    def suites(self, base, proposed):
        """Two policy files with these endpoints. A row is a route, or a mapping with its settings."""
        paths = [self.tmp.with_name(name) for name in ("base.yml", "proposed.yml")]
        for path, rows in zip(paths, (base, proposed)):
            rows = [{"route": row} if type(row) is str else row for row in rows]
            path.write_text(json.dumps({"port": 8001, "endpoints": rows}))
        return paths

    def review_suites(self, base, proposed):
        return R.review_suite(R.native_suite(*self.suites(base, proposed)))

    def test_one_weakened_endpoint_among_reordered_ones(self):
        login = {"route": "/private-login", "name": "login", "max-p95-ms": 250, "max-p99-ms": 400}
        health = {"route": "/private-health", "require-key": "status"}
        weaker = {k: v for k, v in login.items() if k != "max-p99-ms"}
        result = self.review_suites([login, health], [health, weaker])
        self.assertEqual((result["engine"], result["review"]), ("hrg", "REVIEW"))
        first, second = result["endpoints"]
        self.assertEqual((first["base"], first["proposed"], first["name"]), (1, 2, "login"))
        self.assertEqual((first["match"], first["review"]), ("MATCHED", "REVIEW"))
        self.assertEqual(
            first["examples"]["NEWLY_ACCEPTED"]["single_restorations_that_block_this_example"], ["p(99)<=400 ms"]
        )
        self.assertEqual(
            second, {"base": 2, "proposed": 1, "match": "MATCHED", "examples": {}, "review": "NO_RELAXATION_FOUND"}
        )
        self.assertNotIn("private", json.dumps(result))

        # The change of one endpoint is the same as in a review of it alone.
        alone = R.review(*native_pair(*self.suites([login], [weaker])))
        self.assertEqual(alone["examples"], first["examples"])

    def test_order_and_a_stricter_endpoint_are_no_relaxation(self):
        a, b = {"route": "/a", "max-p95-ms": 200}, {"route": "/b", "min-pct": 90}
        for proposed in ([a, b], [b, a], [{**b, "min-pct": 95}, a], [{**b, "name": "renamed"}, a]):
            with self.subTest(proposed=proposed):
                self.assertEqual(self.review_suites([a, b], proposed)["review"], "NO_RELAXATION_FOUND")

    def test_a_weakened_endpoint_is_not_offset_by_a_stricter_one(self):
        a, b = {"route": "/a", "min-pct": 95}, {"route": "/b", "min-pct": 90}
        result = self.review_suites([a, b], [{**a, "min-pct": 90}, {**b, "min-pct": 95}])
        self.assertEqual(result["review"], "REVIEW")
        self.assertEqual([row["review"] for row in result["endpoints"]], ["REVIEW", "NO_RELAXATION_FOUND"])

    def test_added_and_removed_endpoints(self):
        removed = {"base": 2, "proposed": None, "name": "b", "match": "REMOVED", "review": "REVIEW"}
        added = {"base": None, "proposed": 2, "name": "b", "match": "ADDED"}
        b = {"route": "/b", "name": "b"}
        for base, proposed, review, row in (
            (["/a", b], ["/a"], "REVIEW", removed),
            (["/a"], ["/a", b], "NO_RELAXATION_FOUND", added),
        ):
            with self.subTest(review=review):
                result = self.review_suites(base, proposed)
                self.assertEqual((result["review"], result["endpoints"][1]), (review, row))
        # Another route is another endpoint, also under the same name.
        rows = self.review_suites(["/a", b], ["/a", {**b, "route": "/c"}])["endpoints"]
        self.assertEqual([row["match"] for row in rows], ["MATCHED", "REMOVED", "ADDED"])

    def test_the_name_tells_checks_of_one_route_apart(self):
        ok, gone = {"route": "/a", "name": "ok"}, {"route": "/a", "name": "gone", "expect-status": 410}
        result = self.review_suites([ok, gone], [gone, ok])
        self.assertEqual(result["review"], "NO_RELAXATION_FOUND")
        self.assertEqual([(row["base"], row["proposed"]) for row in result["endpoints"]], [(1, 2), (2, 1)])
        rows = self.review_suites([ok, gone], [ok])["endpoints"]
        self.assertEqual([row["match"] for row in rows], ["MATCHED", "REMOVED"])

    def test_suites_that_need_a_manual_review(self):
        named = {"route": "/a", "name": "a"}
        for base, proposed in (
            (["/a", "/a"], ["/a", "/a"]),
            ([named, "/b"], [named, named, "/b"]),
            (["/a", "/b"], [{"route": "/a", "timeout-ms": 500}, "/b"]),
            (["/a", "/b"], ["/a", {"route": "/b", "require-key": "x", "expect-json": "1"}]),
            (["/a"], ["/b"]),
        ):
            with self.subTest(base=base, proposed=proposed), self.assertRaises(ValueError):
                self.review_suites(base, proposed)
        base, head = self.suites(["/a", "/b"], ["/a", "/b"])
        head.write_text(head.read_text().replace("8001", "8002"))
        with self.assertRaises(ValueError):
            R.native_suite(base, head)

    def test_suite_from_the_command_line(self):
        whole = """REVIEW | hrg | policy review only

Endpoint 1 (checkout) of the base policy, 2 of the proposed one | REVIEW
Synthetic example | NEWLY_ACCEPTED | """
        for files, status, texts in (
            (
                ("suite.yml", "suite-change.yml"),
                1,
                (
                    whole,
                    "Restore only p(99)<=400 ms",
                    "Endpoint 2 of the base policy, 1 of the proposed one | NO_RELAXATION_FOUND",
                    "Endpoint 3 (search) of the base policy | REMOVED",
                    "Endpoint 3 of the proposed policy | ADDED",
                ),
            ),
            (("suite.yml", "suite.yml"), 0, ("Endpoint 1 (checkout) of the base policy | NO_RELAXATION_FOUND",)),
        ):
            out = io.StringIO()
            with contextlib.redirect_stdout(out), unittest.mock.patch("socket.socket", side_effect=AssertionError):
                self.assertEqual(R.main(["gate", *(str(D / f) for f in files)]), status)
            for text in texts:
                self.assertIn(text, out.getvalue())

    def with_manifest(self, evidence=None, check="checkout-smoke", text=None, **fields):
        """Exit code and output of both commands for this evidence and a manifest of MEASURED with these changes."""
        path = self.tmp.with_name("manifest.json")
        digest = hashlib.sha256(MEASURED.read_bytes()).hexdigest()
        path.write_text(
            text or json.dumps({"version": 1, "check": "checkout-smoke", "count": 20, "sha256": digest} | fields)
        )
        options = [
            "--count",
            "20",
            "--evidence",
            str(evidence or MEASURED),
            "--manifest",
            str(path),
            "--check",
            check,
            "--json",
        ]
        main, pr = str(D / "main.json"), str(D / "pr.json")
        for command, policies in ((R.evaluate, [main]), (R.main, ["k6", main, pr])):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                try:
                    code = command([*policies, *options])
                except SystemExit as exc:
                    code = exc.code
            yield code, out.getvalue(), err.getvalue()

    def test_evidence_that_matches_its_manifest(self):
        for code, out, _ in self.with_manifest():
            self.assertEqual((code, json.loads(out)["check"]), (1, "checkout-smoke"))
        shipped = json.loads((D / "checkout.manifest.json").read_text())
        self.assertEqual(shipped["sha256"], hashlib.sha256(MEASURED.read_bytes()).hexdigest())

    def test_evidence_that_does_not_match_its_manifest(self):
        # A complete run of its own, with as many requests.
        self.tmp.write_bytes(MEASURED.read_bytes().replace(b"101.472183", b"102.5"))
        self.assertIn(102.5, R.observations(self.tmp, 20)[0])
        longer = self.tmp.with_name("longer")
        longer.write_bytes(MEASURED.read_bytes() + b" ")
        for case in (
            {"evidence": self.tmp},
            {"evidence": longer},
            {"check": "another"},
            {"count": 19},
            {"sha256": "0" * 64},
        ):
            with self.subTest(case=case), unittest.mock.patch.object(R, "verdict", side_effect=AssertionError):
                for code, out, err in self.with_manifest(**case):
                    self.assertEqual((code, out), (2, ""))
                    self.assertIn("does not match the manifest", err)
                    self.assertNotIn("another", err)

    def test_invalid_manifests(self):
        good = {"version": 1, "check": "checkout-smoke", "count": 20, "sha256": "0" * 64}
        cases = [{**good, "url": "HIDDEN"}, {k: v for k, v in good.items() if k != "version"}]
        for key, values in {
            "version": (0, 2, True, "1", 1.0),
            "check": ("https://HIDDEN/", "", "x" * 65, None),
            "count": (True, "20", 20.0),
            "sha256": ("0" * 63, "A" * 64, None),
        }.items():
            cases += [{**good, key: value} for value in values]
        texts = [*map(json.dumps, cases), "[]", "HIDDEN", '{"version": 1, "version": 1}', json.dumps(good) + " " * 4096]
        for text in texts:
            with (
                self.subTest(text=text[:80]),
                unittest.mock.patch.object(R, "observations", side_effect=AssertionError),
            ):
                for code, out, err in self.with_manifest(text=text):
                    self.assertEqual((code, out), (2, ""))
                    self.assertIn("invalid", err)
                    self.assertNotIn("HIDDEN", err)

    def test_evidence_over_the_limit_with_a_manifest(self):
        with unittest.mock.patch.object(R, "MAX_EVIDENCE", MEASURED.stat().st_size - 1):
            for code, out, err in self.with_manifest():
                self.assertEqual((code, out), (2, ""))
                self.assertNotIn("does not match", err)

    def summary(self, *args):
        """Exit code, standard output and standard error of a review with --markdown."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = R.main([*map(str, args), "--markdown"])
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def test_summary_keeps_recorded_and_synthetic_apart(self):
        recorded = ("--count", 20, "--evidence", MEASURED)
        main, pr, keep = (D / name for name in ("main.json", "pr.json", "keep-p99.json"))
        code, out, _ = self.summary("k6", main, pr, *recorded)
        self.assertEqual(code, 1)
        self.assertIn("### Policy review: REVIEW\n", out)
        self.assertIn(
            "| **Recorded run**: newly accepted | base | BLOCK | 0/20 | 151.805 ms | 751.049 ms | p(99)<=400 ms |\n"
            "|  | proposed | PASS | 0/20 | 151.805 ms | 751.049 ms | none |\n"
            "| **Synthetic example**: newly accepted (1 × 471 ms, 19 × 100 ms) | base | BLOCK |",
            out,
        )
        self.assertIn("- Recorded run: restoring only `p(99)<=400 ms` blocks it.\n", out)
        self.assertIn("never approves a deployment", out)
        # The summary is the one shown in the docs.
        shown = (D.parents[1] / "docs/policy-review.md").read_text(encoding="utf-8")
        self.assertIn("\n".join(f"> {line}".rstrip() for line in out.strip().split("\n")), shown)

        code, out, _ = self.summary("k6", main, keep, *recorded)
        self.assertEqual(code, 0)
        self.assertIn("**Recorded run**: same decision | base | BLOCK", out)
        self.assertIn("**Synthetic example**: newly blocked", out)

    def test_summary_when_recorded_and_synthetic_disagree(self):
        loose = self.tmp.with_name("loose.json")
        loose.write_text(json.dumps({"thresholds": {"http_req_duration": ["p(95)<=250", "p(99)<=500"]}}))
        base = self.tmp.with_name("base.json")
        base.write_text(json.dumps({"thresholds": {"http_req_duration": ["p(95)<=250", "p(99)<=400"]}}))
        code, out, _ = self.summary("k6", base, loose, "--count", 20, "--evidence", MEASURED)
        self.assertEqual(code, 1)
        self.assertIn("**Recorded run**: same decision", out)
        self.assertIn("**Synthetic example**: newly accepted", out)

    def test_summary_without_a_recorded_run(self):
        main, pr = D / "main.json", D / "pr.json"
        for proposed, status, title in ((pr, 1, "REVIEW"), (main, 0, "no relaxation found")):
            code, out, _ = self.summary("k6", main, proposed, "--count", 20)
            self.assertEqual(code, status)
            self.assertIn(f"### Policy review: {title}\n", out)
            self.assertIn("No recorded run was compared.", out)
            self.assertNotIn("**Recorded run**", out)
            self.assertNotRegex(out.lower(), r"\b(approved|safe)\b")

    def test_no_summary_of_invalid_input(self):
        self.tmp.write_text("PRIVATE")
        for args in (
            ("k6", D / "main.json", self.tmp, "--count", 20),
            ("k6", D / "main.json", D / "pr.json", "--count", 20, "--evidence", self.tmp),
            ("gate", D / "base.yml", self.tmp),
            ("k6", D / "main.json", D / "pr.json", "--count", 20, "--json"),
        ):
            with self.subTest(args=args):
                code, out, err = self.summary(*args)
                self.assertEqual((code, out), (2, ""))
                self.assertNotIn("PRIVATE", err)

    def test_summary_of_several_endpoints(self):
        code, out, _ = self.summary("gate", D / "suite.yml", D / "suite-change.yml")
        self.assertEqual(code, 1)
        places = [
            out.index(text)
            for text in (
                "No recorded run was compared.",
                "#### Endpoint 1 `checkout` of the base policy, 2 of the proposed one\n",
                "- Synthetic example (1 × 401 ms, 19 × 100 ms): restoring only `p(99)<=400 ms` blocks it.",
                "#### Endpoint 3 `search` of the base policy\n\nRemoved: the proposed policy does not check it.",
                "- Endpoint 2 of the base policy, 1 of the proposed one: no relaxation found.",
                "- Endpoint 3 of the proposed policy: added, nothing to compare it with.",
            )
        ]
        self.assertEqual(places, sorted(places))
        self.assertEqual(out.count("No recorded run"), 1)

    def test_a_name_cannot_write_into_the_summary(self):
        rows = [{"route": "/private", "name": "`<img src=x>` | [a](b)", "min-pct": 95}, "/b"]
        code, out, _ = self.summary("gate", *self.suites(rows, [{**rows[0], "min-pct": 90}, "/b"]))
        self.assertEqual(code, 1)
        self.assertIn("#### Endpoint 1 `'<img src=x>' | [a](b)` of the base policy\n", out)
        self.assertNotIn("private", out)

    def test_summary_of_a_response_check(self):
        code, out, _ = self.summary("gate", D / "with-key.yml", D / "without-key.yml")
        self.assertEqual(code, 1)
        self.assertIn("**Synthetic response**: newly accepted (require-key, HTTP 200 for every request)", out)
        self.assertIn("| min-pct 95 (response: missing_key) |", out)
        self.assertIn("restoring only `require-key` blocks it.", out)

    def test_manifest_and_check_come_together(self):
        manifest, main = str(D / "checkout.manifest.json"), str(D / "main.json")
        recorded = ["--count", "20", "--evidence", str(MEASURED)]
        for args in (
            [*recorded, "--manifest", manifest],
            [*recorded, "--check", "checkout-smoke"],
            ["--count", "20", "--manifest", manifest, "--check", "checkout-smoke"],
        ):
            with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as exc:
                    R.main(["k6", main, main, *args])
                self.assertEqual(exc.exception.code, 2)
        gate = str(D / "suite.yml")
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
            R.main(["gate", gate, gate, "--manifest", manifest, "--check", "checkout-smoke"])
        self.assertEqual(exc.exception.code, 2)
