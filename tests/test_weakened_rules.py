"""The list of weakened rules in the versioned report of `review gate`."""

import contextlib
import io
import json
import random
import tempfile
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator

from http_release_gate import review as R

ROOT = Path(__file__).resolve().parents[1]
VALIDATOR = Draft202012Validator(json.loads((ROOT / "docs/policy-review-v1.schema.json").read_text(encoding="utf-8")))
KEY = {"require-key": "items"}
# The settings of the base and of the proposed policy, and each weakened rule with its two values.
PAIRS = {
    "nothing": ({"max-p95-ms": 250}, {"max-p95-ms": 250}, []),
    "a stricter limit": ({"max-p95-ms": 250}, {"max-p95-ms": 200}, []),
    "a new check": ({}, {"max-p99-ms": 400, **KEY, "min-items": 1}, []),
    "a higher limit": ({"max-p95-ms": 200}, {"max-p95-ms": 250}, [("max-p95-ms", "LOOSER", 200, 250)]),
    "another one covers it": ({"max-p95-ms": 300}, {"max-p99-ms": 200}, [("max-p95-ms", "REMOVED", 300, None)]),
    "two rules at once": (
        {"max-p99-ms": 400, "max-error-pct": 1},
        {"max-error-pct": 5},
        [("error-budget", "LOOSER", 1, 5), ("max-p99-ms", "REMOVED", 400, None)],
    ),
    "the same budget in another form": ({"min-pct": 99}, {"max-error-pct": 1}, []),
    "a budget dropped for the default": ({"max-error-pct": 0.25}, {}, [("error-budget", "LOOSER", 0.25, 5)]),
    "a default written down": ({}, {"min-pct": 95, "samples": 20, "expect-status": [200]}, []),
    "more samples": ({"samples": 19}, {"samples": 20}, [("samples", "NOT_COMPARABLE", 19, 20)]),
    "more statuses": (
        {"expect-status": [204, 200]},
        {"expect-status": [200, 204, 503]},
        [("expect-status", "LOOSER", [200, 204], [200, 204, 503])],
    ),
    "fewer statuses": ({"expect-status": [200, 204]}, {"expect-status": 204}, []),
    "another status": ({}, {"expect-status": 204}, [("expect-status", "NOT_COMPARABLE", [200], [204])]),
    "the same header, another content type": (
        {"require-header": "X-One", "expect-content-type": "text/plain"},
        {"require-header": "x-one", "expect-content-type": "text/html"},
        [("expect-content-type", "NOT_COMPARABLE", None, None)],
    ),
    "looser lengths": (
        KEY | {"min-items": 2, "max-items": 3},
        KEY | {"min-items": 1, "max-items": 4},
        [("min-items", "LOOSER", 2, 1), ("max-items", "LOOSER", 3, 4)],
    ),
    "a length of another key": (
        KEY | {"min-items": 1},
        {"require-key": "results", "min-items": 1},
        [("require-key", "NOT_COMPARABLE", None, None), ("min-items", "NOT_COMPARABLE", 1, 1)],
    ),
    "any number": (
        KEY | {"expect-type": "integer"},
        KEY | {"expect-type": "number"},
        [("expect-type", "LOOSER", None, None)],
    ),
    "only integers": (KEY | {"expect-type": "number"}, KEY | {"expect-type": "integer"}, []),
    "another type": (
        KEY | {"expect-type": "string"},
        KEY | {"expect-type": "number"},
        [("expect-type", "NOT_COMPARABLE", None, None)],
    ),
}
CHOICES = {
    "samples": (10, 19, 20),
    "max-p95-ms": (200, 300),
    "max-p99-ms": (250, 400),
    "max-error-pct": (0, 1, 5, 10),
    "expect-status": ([200], [200, 204], [204]),
    "expect-content-type": ("text/plain", "text/html"),
    "require-header": ("X-One", "X-Two"),
    "require-key": ("items", "results"),
    "expect-type": ("array",),
    "min-items": (1, 2),
    "max-items": (2, 3),
}


class WeakenedRuleTests(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.TemporaryDirectory()
        self.addCleanup(self.work.cleanup)

    def endpoint(self, *sides):
        """The entry of one endpoint in the report on these two settings."""
        files = []
        for name, settings in zip(("base", "proposed"), sides):
            files.append(Path(self.work.name, name))
            files[-1].write_text(json.dumps({"port": 1, "endpoints": [{"route": "/a", **settings}]}), encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = R.main(["gate", *map(str, files), "--format", "json-v1"])
        report = json.loads(out.getvalue())
        VALIDATOR.validate(report)
        self.assertEqual(code, int(report["review"] == "REVIEW"))
        return report["findings"][0]

    def test_each_weakened_rule_is_listed_with_its_values(self):
        for name, (base, proposed, expected) in PAIRS.items():
            with self.subTest(name):
                rows = self.endpoint(base, proposed)["weakened"]
                self.assertEqual([(r["check"], r["result"], r["base"], r["proposed"]) for r in rows], expected)

    def test_a_rule_names_the_cases_that_it_blocks_again(self):
        found = self.endpoint({"max-p99-ms": 400, **KEY}, {})
        self.assertEqual([case["restorations"] for case in found["synthetic"]], [["p(99)<=400 ms"], ["require-key"]])
        self.assertEqual({r["check"]: r["cases"] for r in found["weakened"]}, {"max-p99-ms": [1], "require-key": [2]})
        # The search stops at the first case, so the error budget has none here. Alone it gets one.
        both = self.endpoint(*PAIRS["two rules at once"][:2])["weakened"]
        self.assertEqual([row["cases"] for row in both], [[], [1]])
        alone, = self.endpoint({"max-error-pct": 1}, {"max-error-pct": 5})["weakened"]
        self.assertEqual(alone["cases"], [1])

    def test_no_case_is_newly_accepted_without_a_weakened_rule(self):
        pick, accepted = random.Random(172), 0
        for _ in range(150):
            sides = []
            for _ in range(2):
                side = {name: pick.choice(values) for name, values in CHOICES.items() if pick.random() < 0.5}
                if "require-key" not in side:
                    side = {k: v for k, v in side.items() if k not in ("expect-type", "min-items", "max-items")}
                sides.append(side)
            with self.subTest(sides):
                found = self.endpoint(*sides)
                places = {r["check"]: r["cases"] for r in found["weakened"]}
                self.assertTrue(places or found["review"] == "NO_RELAXATION_FOUND")
                accepted += found["review"] == "REVIEW"
                # Every restoration belongs to a listed rule, and every rule names all of its cases.
                cases = enumerate(found["synthetic"], 1)
                restored = sorted((i, R.restored_check(label)) for i, case in cases for label in case["restorations"])
                self.assertEqual(restored, sorted((i, check) for check, where in places.items() for i in where))
        self.assertGreater(accepted, 50)

    def test_a_pair_of_k6_policies_has_no_list(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            R.main(["demo", "--format", "json-v1"])
        self.assertIsNone(json.loads(out.getvalue())["findings"][0]["weakened"])


if __name__ == "__main__":
    unittest.main()
