"""k6 thresholds for one group of requests, such as http_req_duration{name:checkout}."""

import contextlib
import io
import json
import tempfile
import unittest
from itertools import product
from pathlib import Path

from test_review_reference import blocks, rebuilt

from http_release_gate import review as R

D = Path(__file__).resolve().parents[1] / "examples" / "policy-review"
RUN, BASE, PROPOSED = (D / name for name in ("groups.ndjson", "groups-main.json", "groups-pr.json"))
CHECKOUT, SEARCH = "{name:checkout}", "{name:search}"
GROUPS = {"checkout": 20, "search": 20}
OPTIONS = ("--count", 40, "--group", "checkout=20", "--group", "search=20")


def policy(thresholds, count=40, groups=None):
    return R.k6({"thresholds": thresholds}, count, GROUPS if groups is None else groups)


def reference(rules, sizes, stream):
    """Whether these rules block the run, decided apart for each group by the reference that knows no groups."""
    ends = [sum(sizes[: i + 1]) for i in range(len(sizes))]
    parts = {i: stream[end - size : end] for i, (size, end) in enumerate(zip(sizes, ends), 1)} | {None: stream}
    return any(blocks(R.Policy("k6", len(parts[r.group]), (R.Rule(r.metric, r.op, r.cap),)), parts[r.group]) for r in rules)


class GroupTests(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.TemporaryDirectory()
        self.addCleanup(self.work.cleanup)

    def file(self, name, content):
        path = Path(self.work.name) / name
        path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
        return path

    def call(self, command, *args):
        """Exit code, standard output and standard error."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = command(list(map(str, args)))
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def test_measurements_and_verdicts_are_those_of_k6(self):
        # From the summary of k6 v2.4.0, which wrote the run: each expression and whether k6 calls it crossed.
        duration = ("p(95)<=250", "p(99)<=400", "p(95)<=600", "p(99)<=700")
        verdicts = {"": (False, True, False, False), CHECKOUT: (True, True, False, False), SEARCH: (False,) * 4}
        values, bad, groups = R.observations(RUN, 40, groups=GROUPS)
        for selector, crossed in verdicts.items():
            for expression, expected in zip(duration, crossed):
                with self.subTest(selector=selector, expression=expression):
                    result = R.verdict(policy({R.DURATION + selector: [expression]}), sorted(values), bad, groups)
                    self.assertEqual(result["decision"], "BLOCK" if expected else "PASS")
        self.assertAlmostEqual(result["p95_ms"], 120.78449414999886)
        self.assertAlmostEqual(result["p99_ms"], 500.56613809)
        for row, p95, p99 in zip(result["groups"], (500.54050745, 40.58163445), (500.57529189, 40.59202289)):
            self.assertEqual((row["count"], row["failures"]), (20, 0))
            self.assertAlmostEqual(row["p95_ms"], p95)
            self.assertAlmostEqual(row["p99_ms"], p99)

    def test_a_slow_group_disappears_in_the_global_percentile(self):
        result = json.loads(self.call(R.main, "k6", BASE, PROPOSED, *OPTIONS, "--evidence", RUN, "--json")[1])
        self.assertEqual(result["observed"]["change"], "NEWLY_ACCEPTED")
        self.assertEqual(result["observed"]["base"]["violated"], ["group 1: p(95)<=250 ms"])
        self.assertEqual(
            result["observed"]["single_restorations_that_block_this_example"], ["group 1: p(95)<=250 ms"]
        )
        for args, expected in (
            ((R.main, "k6", BASE, PROPOSED), 1),
            ((R.main, "k6", BASE, BASE), 0),
            ((R.evaluate, BASE), 1),
            ((R.evaluate, PROPOSED), 0),
        ):
            with self.subTest(args=args):
                self.assertEqual(self.call(*args, *OPTIONS, "--evidence", RUN)[0], expected)
        out = self.call(R.main, "k6", BASE, PROPOSED, *OPTIONS, "--evidence", RUN)[1]
        self.assertIn("\n  group 1: 0/20 failures | p95 500.541 ms | p99 500.575 ms\n", out)
        out = self.call(R.main, "k6", BASE, PROPOSED, *OPTIONS, "--evidence", RUN, "--markdown")[1]
        self.assertIn("\n|  | group 1 |  | 0/20 | 500.541 ms | 500.575 ms |  |\n", out)

    def test_failures_count_for_their_own_group(self):
        lines = RUN.read_text(encoding="utf-8").splitlines()
        failed = [i for i, line in enumerate(lines) if R.FAILED in line and "search" in line][:2]
        for i in failed:
            lines[i] = lines[i].replace('"value":0', '"value":1')
        values, bad, groups = R.observations(self.file("run", "\n".join(lines)), 40, groups=GROUPS)
        self.assertEqual((bad, [part[1] for part in groups]), (2, [0, 2]))
        for selector, blocked in (("", False), (CHECKOUT, False), (SEARCH, True)):
            result = R.verdict(policy({R.FAILED + selector: ["rate<0.1"]}), sorted(values), bad, groups)
            self.assertEqual(result["decision"], "BLOCK" if blocked else "PASS")

    def test_the_decision_is_one_for_the_whole_run(self):
        # The group has every request, so its limit is the global one.
        groups = {"all": 20}
        one = policy({R.DURATION + "{name:all}": ["p(95)<=250"]}, 20, groups)
        same = policy({R.DURATION: ["p(95)<=250"]}, 20, groups)
        self.assertEqual(R.review(one, same, groups=groups)["review"], "NO_RELAXATION_FOUND")
        # A limit of each group is no replacement for a missing one.
        both = policy({R.DURATION + CHECKOUT: ["p(95)<=250"], R.DURATION + SEARCH: ["p(95)<=250"]})
        result = R.review(both, policy({R.DURATION + SEARCH: ["p(95)<=250"]}), groups=GROUPS)
        self.assertEqual(set(result["examples"]), {"NEWLY_ACCEPTED"})

    def test_examples_and_restorations_hold_for_the_reference(self):
        seen = set()
        metrics = (("p(95)", (None, 100, 200)), ("rate", (None, 0.2, 0.5)))
        for sizes, (metric, values) in product(((3, 2, 1), (2, 2, 0)), metrics):
            limits = [
                tuple(R.Rule(metric, "<=", cap, group) for group, cap in zip((1, 2, None), caps) if cap is not None)
                for caps in product(values, repeat=3)
            ]
            for old, new in product(limits, repeat=2):
                before, after = (R.Policy("k6", sum(sizes), rules, groups=sizes[:2]) for rules in (old, new))
                for change, row in R.group_examples(before, after).items():
                    stream = rebuilt(row)
                    was, now = (reference(rules, sizes, stream) for rules in (old, new))
                    self.assertEqual((was, now), (change == "NEWLY_ACCEPTED", change == "NEWLY_BLOCKED"), (old, new, row))
                    single = [
                        rule.label()
                        for rule in old
                        if change == "NEWLY_ACCEPTED"
                        and reference(
                            [r for r in new if (r.metric, r.group) != (rule.metric, rule.group)] + [rule], sizes, stream
                        )
                    ]
                    self.assertEqual(row["single_restorations_that_block_this_example"], single)
                    seen.add((change, len(single), sum(row["base"]["groups"][i]["failures"] for i in (0, 1)) > 0))
        self.assertGreater(len(seen), 5)

    def test_unsupported_selectors(self):
        for selector in (
            "{name:other}",
            "{group:checkout}",
            "{name:checkout,status:200}",
            "{ name:checkout }",
            "{name:http://127.0.0.1/checkout}",
            "{name:*}",
            "{name:}",
            "{}",
        ):
            with self.subTest(selector=selector), self.assertRaises(ValueError):
                policy({R.DURATION + selector: ["p(95)<=250"]})
        with self.assertRaises(ValueError):
            policy({R.DURATION + CHECKOUT: ["p(95)<=250", "p(95)<=300"]})

    def test_wrong_or_ambiguous_groups_exit_2(self):
        for groups in (
            [],
            ["search=20"],
            ["checkout=19"],
            ["checkout=20", "absent=1"],
            ["checkout=20", "checkout=20"],
            ["checkout=20", "search=21"],
            ["checkout=0"],
            ["checkout"],
            ["=20"],
            ["checkout=20", *(f"g{i}=1" for i in range(10))],
        ):
            options = [part for group in groups for part in ("--group", group)]
            for command in ((R.main, "k6", BASE, PROPOSED), (R.evaluate, BASE)):
                with self.subTest(groups=groups, command=command[0]):
                    code, out, _ = self.call(*command, "--count", 40, *options, "--evidence", RUN)
                    self.assertEqual((code, out), (2, ""))
        for args in (("demo",), ("gate", D / "base.yml", D / "change.yml")):
            self.assertEqual(self.call(R.main, *args, "--group", "checkout=20")[:2], (2, ""))

    def test_no_name_is_printed(self):
        run = self.file("run", RUN.read_text(encoding="utf-8").replace("checkout", "marker").replace("search", "http://marker/"))
        base = self.file("base", BASE.read_text(encoding="utf-8").replace("checkout", "marker"))
        for count, code in (("marker=20", 1), ("marker=19", 2)):
            for form in ((), ("--json",), ("--markdown",), ("--format", "json-v1")):
                with self.subTest(count=count, form=form):
                    result = self.call(R.main, "k6", base, PROPOSED, "--count", 40, "--group", count, "--evidence", run, *form)
                    self.assertEqual(result[0], code)
                    self.assertNotIn("marker", "".join(result[1:]))


if __name__ == "__main__":
    unittest.main()
