"""Compare policy review with a reference that shares no arithmetic with it.

The reference works with exact fractions and from the definitions:

- Nearest rank (native): p95 is the smallest sample with at least 95% of the samples at or below it.
- Interpolation (k6): the sorted samples lie at equal steps from 0% to 100%, joined by straight lines. p95 is the
  height at 95%. See ``TrendSink.P`` and its tests in https://github.com/grafana/k6/blob/master/metrics/sink.go.
- A `<=` limit fails above its value and a `<` limit also on it. `min-pct` fails below its share of successes.

k6 and the review calculate in binary floats, so an interpolated value that is on a limit on paper can be one rounding
step beside it. The reference takes a k6 value within TOLERANCE of a limit as equal. Nearest rank stays exact.

The search in `review` is bounded. That it misses nothing here holds for these small policies and samples only, and
proves nothing about others.
"""

import unittest
from fractions import Fraction
from itertools import pairwise, product

from http_release_gate import review as R

TOLERANCE = Fraction(1, 10**9)


def nearest_rank(samples, percent):
    return min(v for v in samples if 100 * sum(w <= v for w in samples) >= percent * len(samples))


def interpolated(samples, percent):
    heights = sorted(map(Fraction, samples))
    if len(heights) == 1:
        return heights[0]
    step = Fraction(100, len(heights) - 1)
    for i, (low, high) in enumerate(pairwise(heights)):
        if i * step <= percent <= (i + 1) * step:
            return low + (high - low) * (percent - i * step) / step


def blocks(policy, stream):
    """The policy's own decision about its first samples. `stream` holds (latency, failed) in request order."""
    seen = stream[: policy.count]
    latencies, failed = [ms for ms, _ in seen], sum(bad for _, bad in seen)
    for rule in policy.rules:
        limit = Fraction(str(rule.cap))
        if rule.metric == "rate":
            value = Fraction(failed, policy.count)
        else:
            percent = {"p(95)": 95, "p(99)": 99}[rule.metric]
            value = (nearest_rank if policy.engine == "hrg" else interpolated)(latencies, percent)
            if policy.engine == "k6" and abs(value - limit) < TOLERANCE:
                value = limit
        if value > limit or (value == limit and rule.op == "<"):
            return True
    return policy.minimum is not None and 100 * (policy.count - failed) < policy.minimum * policy.count


def change(before, after, stream):
    was, now = blocks(before, stream), blocks(after, stream)
    return None if was == now else "NEWLY_ACCEPTED" if was else "NEWLY_BLOCKED"


def rebuilt(example):
    """The requests of an example, from its report alone."""
    latencies = [ms for ms, times in example["runs"] for _ in range(times)]
    failed = {i for first, last in example["failed_ranges"] for i in range(first, last + 1)}
    return [(ms, i in failed) for i, ms in enumerate(latencies, 1)]


def restorations(before, after):
    """Each setting of `before`, put back alone into `after`."""
    for rule in before.rules:
        others = tuple(r for r in after.rules if r.metric != rule.metric)
        yield rule.label(), R.Policy(after.engine, after.count, (*others, rule), after.minimum)
    if before.minimum is not None:
        yield f"min-pct {before.minimum}", R.Policy(after.engine, after.count, after.rules, before.minimum)
    if before.count != after.count:
        yield f"samples {before.count}", R.Policy(after.engine, before.count, after.rules, after.minimum)


def policies(engine, counts, operators, p95, p99, rates=(None,), minimums=(None,)):
    for count, op, *limits, minimum in product(counts, operators, p95, p99, rates, minimums):
        named = zip(("p(95)", "p(99)", "rate"), limits)
        yield R.Policy(engine, count, tuple(R.Rule(m, op, cap) for m, cap in named if cap is not None), minimum)


class ReferenceTests(unittest.TestCase):
    def test_reference_percentiles(self):
        # k6: TestTrendSink in metrics/sink_test.go.
        ten = [0, 100, 30, 80, 70, 60, 50, 40, 90, 20]
        for samples, percent, expected in (
            ([10], 95, "10"),
            ([5, 10], 95, "9.75"),
            ([5, 10], 99, "9.95"),
            (ten, 95, "95.5"),
            (ten, 99, "99.1"),
        ):
            with self.subTest(engine="k6", samples=samples, percent=percent):
                self.assertEqual(interpolated(samples, percent), Fraction(expected))
                self.assertAlmostEqual(R.percentile(sorted(samples), percent, "k6"), float(expected), places=9)
        # Nearest rank, counted by hand: 95% of 20 samples are 19 samples, of 19 they are 18.05, so all 19.
        for samples, percent, expected in (
            ([10], 95, 10),
            ([5, 10], 95, 10),
            (range(1, 20), 95, 19),
            (range(1, 21), 95, 19),
            (range(1, 22), 95, 20),
            (range(1, 100), 99, 99),
            (range(1, 101), 99, 99),
            (range(1, 102), 99, 100),
        ):
            with self.subTest(engine="hrg", samples=samples, percent=percent):
                self.assertEqual(nearest_rank(samples, percent), expected)
                self.assertEqual(R.percentile(list(samples), percent, "hrg"), expected)

    def test_percentiles_of_every_sample_count(self):
        for n, percent in product(range(1, 201), (95, 99)):
            samples = [i * i for i in range(n)]  # No two steps are equal, so a wrong neighbour shows.
            with self.subTest(samples=n, percent=percent):
                self.assertEqual(R.percentile(samples, percent, "hrg"), nearest_rank(samples, percent))
                exact = float(interpolated(samples, percent))
                self.assertAlmostEqual(R.percentile(samples, percent, "k6"), exact, places=6)

    def test_failure_counts_beside_an_error_limit(self):
        # Every count of failures around the limit, for limits that no whole count of these samples meets exactly too.
        for n, limit, op in product((1, 3, 7, 19, 20, 60, 100), (0, 0.0001, 0.01, 0.05, 0.1, 0.3333, 1), ("<=", "<")):
            if limit == 0 and op == "<":
                continue
            policy = R.Policy("k6", n, (R.Rule("rate", op, limit),))
            for failed in range(n + 1):
                with self.subTest(samples=n, rule=policy.rules[0].label(), failed=failed):
                    stream = [(0, i < failed) for i in range(n)]
                    decision = R.verdict(policy, [0] * n, failed)["decision"]
                    self.assertEqual(decision == "BLOCK", blocks(policy, stream))

    def check_pairs(self, chosen, latencies):
        """Review each pair and compare it with every order of these latencies and failures."""
        longest = max(p.count for p in chosen)
        streams = list(product(product(latencies, (False, True)), repeat=longest))
        # Policies of fewer samples decide on a prefix: judge each prefix once.
        decided = []
        for policy in chosen:
            known = {s: blocks(policy, s) for s in {stream[: policy.count] for stream in streams}}
            decided.append([known[stream[: policy.count]] for stream in streams])
        misses, seen = [], set()
        for (before, was), (after, now) in product(zip(chosen, decided), repeat=2):
            examples = R.review(before, after)["examples"]
            for name, example in examples.items():
                stream = rebuilt(example)
                self.assertEqual(len(stream), max(before.count, after.count))
                self.assertEqual(change(before, after, stream), name, (before, after, example))
                expected = [label for label, policy in restorations(before, after) if blocks(policy, stream)]
                if name == "NEWLY_ACCEPTED":
                    stated = example["single_restorations_that_block_this_example"]
                    self.assertEqual(stated, expected, (before, after, example))
                seen.add(name)
            pairs = set(zip(was, now))
            for name, flip in (("NEWLY_ACCEPTED", (True, False)), ("NEWLY_BLOCKED", (False, True))):
                if flip in pairs and name not in examples:
                    misses.append((name, before, after))
        self.assertEqual(seen, {"NEWLY_ACCEPTED", "NEWLY_BLOCKED"})
        # A miss is a gap in the search for this pair, to be looked at. No miss is no proof for other pairs.
        self.assertEqual(misses, [])

    def test_all_small_native_pairs(self):
        limits = (None, 100, 200)
        budgets = [*policies("hrg", (1, 2, 3), ("<=",), limits, limits, minimums=(0, 67, 100))]
        self.check_pairs(budgets, (0, 100, 101, 201))

    def test_all_small_k6_pairs(self):
        chosen = [*policies("k6", (1, 2, 3), ("<=", "<"), (None, 100, 200), (None, 200), (None, 0.3333))]
        self.check_pairs(chosen, (0, 100, 200, 300, 3000))


if __name__ == "__main__":
    unittest.main()
