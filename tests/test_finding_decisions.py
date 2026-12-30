"""The decisions on single findings, on one made-up pull request: findings 1 and 2, reviewers A and B, author C, outsider D."""

import contextlib
import copy
import io
import json
import random
import tempfile
import unittest
from pathlib import Path

from http_release_gate import review as R
from tools import finding_decisions as F

ROOT = Path(__file__).resolve().parents[1]

A, B, C, D, BOT = 11, 12, 13, 14, 15
HEAD, OLD = "a" * 40, "b" * 40
PENDING, APPROVED, REJECTED = "PENDING", "APPROVED", "REJECTED"


def policy(*endpoints, **settings):
    return json.dumps({"port": 1, "endpoints": [*endpoints, {"route": "/a", "name": "secret-name", **settings}]}).encode()


BASE = policy(**{"max-p99-ms": 400, "max-error-pct": 1})


def report(base, proposed):
    """The report that `review gate` really makes of these two policies."""
    with tempfile.TemporaryDirectory() as work:
        files = [Path(work, name) for name in ("base", "proposed")]
        for file, content in zip(files, (base, proposed)):
            file.write_bytes(content)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            R.main(["gate", *map(str, files), "--format", "json-v1"])
    return out.getvalue().encode()


FACTS = {
    "repository_id": 1001,
    "pull_request": {"number": 42, "head_sha": HEAD, "author_id": C},
    "commits": [{"sha": sha, "author_id": C, "committer_id": None} for sha in (OLD, HEAD)],
    "base_policy": BASE,
    "report": report(BASE, policy(**{"max-error-pct": 5})),
    "reviewers": [A, B],
}


def ids(**changes):
    return [finding["id"] for finding in F.decide(**FACTS | changes, comments=[])["findings"]]


ONE, TWO = ids()


def say(*bodies):
    """Comments in the order of their IDs. Each is an author with a text, and `True` when it was edited."""
    return [
        {
            "id": 100 + i,
            "author_id": author,
            "author_type": "Bot" if author == BOT else "User",
            "last_edited_at": "2026-12-30T00:00:00Z" if edited else None,
            "body": body,
        }
        for i, (author, body, *edited) in enumerate(bodies)
    ]


def states(result):
    return [finding["state"] for finding in result["findings"]]


def approve(identity):
    return f"/policy approve {identity}"


def reject(identity):
    return f"/policy reject {identity}"


def revoke(identity):
    return f"/policy revoke {identity}"


MOVED = {
    "pull_request": FACTS["pull_request"] | {"head_sha": "c" * 40},
    "commits": [*FACTS["commits"], {"sha": "c" * 40, "author_id": C, "committer_id": C}],
}
BOTH = [(A, approve(ONE)), (A, approve(TWO))]
# The comments, the states of both findings, and what else is different. No fact names the commit of the default
# branch, so a merge there that leaves the policy alone is the case "A approves 1".
CASES = {
    "none": ([], [PENDING, PENDING], {}),
    "A approves 1": ([(A, approve(ONE))], [APPROVED, PENDING], {}),
    "A approves both, B rejects 2": ([*BOTH, (B, reject(TWO))], [APPROVED, REJECTED], {}),
    "the same, then B revokes 2": ([*BOTH, (B, reject(TWO)), (B, revoke(TWO))], [APPROVED, APPROVED], {}),
    "B rejects 1, B approves 1": ([(B, reject(ONE)), (B, approve(ONE))], [APPROVED, PENDING], {}),
    "A approves 1, A revokes 1": ([(A, approve(ONE)), (A, revoke(ONE))], [PENDING, PENDING], {}),
    "B rejects 1, A revokes 1": ([(B, reject(ONE)), (A, revoke(ONE))], [REJECTED, PENDING], {}),
    "C approves both": ([(C, approve(ONE)), (C, approve(TWO))], [PENDING, PENDING], {}),
    "D approves both": ([(D, approve(ONE)), (D, approve(TWO))], [PENDING, PENDING], {}),
    "C is in the list": ([(C, approve(ONE))], [PENDING, PENDING], {"reviewers": [A, B, C]}),
    "a new commit": ([(A, approve(ONE))], [PENDING, PENDING], MOVED),
    "another base policy": ([(A, approve(ONE))], [PENDING, PENDING], {"base_policy": BASE + b"\n"}),
    "another report": ([(A, approve(ONE))], [PENDING, PENDING], {"report": FACTS["report"] + b"\n"}),
    "another repository": ([(A, approve(ONE))], [PENDING, PENDING], {"repository_id": 1002}),
    "another pull request": (
        [(A, approve(ONE))],
        [PENDING, PENDING],
        {"pull_request": FACTS["pull_request"] | {"number": 43}},
    ),
    "A edits the first of two": ([(A, approve(ONE), True), (A, approve(TWO))], [PENDING, APPROVED], {}),
    "A is removed from the list": ([(A, approve(ONE))], [PENDING, PENDING], {"reviewers": [B]}),
    "A wrote a commit": (
        [(A, approve(ONE)), (B, approve(TWO))],
        [PENDING, APPROVED],
        {"commits": [{"sha": OLD, "author_id": A, "committer_id": C}, FACTS["commits"][1]]},
    ),
    "A committed for another": (
        [(A, approve(ONE)), (B, approve(TWO))],
        [PENDING, APPROVED],
        {"commits": [{"sha": OLD, "author_id": C, "committer_id": A}, FACTS["commits"][1]]},
    ),
    "A opened it": (
        [(A, approve(ONE)), (B, approve(TWO))],
        [PENDING, APPROVED],
        {"pull_request": FACTS["pull_request"] | {"author_id": A}},
    ),
    "a bot in the list": ([(BOT, approve(ONE))], [PENDING, PENDING], {"reviewers": [A, B, BOT]}),
    "a deleted account": ([(None, approve(ONE))], [PENDING, PENDING], {}),
    # An edit can only take something away.
    "B edits a rejection": ([*BOTH, (B, reject(TWO), True)], [APPROVED, REJECTED], {}),
    "B edits it and approves": ([(B, reject(TWO), True), (B, approve(TWO))], [PENDING, APPROVED], {}),
    "A edits a revocation": ([(A, approve(ONE)), (A, revoke(ONE), True)], [PENDING, PENDING], {}),
    "B rejects 1, an edit revokes it": ([(B, reject(ONE)), (B, revoke(ONE), True)], [REJECTED, PENDING], {}),
    "B rejects 1, an edit approves it": ([(B, reject(ONE)), (B, approve(ONE), True)], [REJECTED, PENDING], {}),
}


class FindingDecisionTests(unittest.TestCase):
    def test_each_case_twice_and_in_another_order(self):
        for name, (bodies, expected, changes) in CASES.items():
            with self.subTest(name):
                comments = say(*bodies)
                result = F.decide(**FACTS | changes, comments=comments)
                self.assertEqual(states(result), expected)
                again = copy.deepcopy([*reversed(comments), *comments])
                self.assertEqual(json.dumps(F.decide(**FACTS | changes, comments=again)), json.dumps(result))

    def test_a_result_says_who_decided_and_never_authorizes(self):
        for bodies, expected in (
            ([], PENDING),
            (BOTH[:1], PENDING),
            ([(A, approve(ONE)), (B, reject(TWO))], REJECTED),
            ([*BOTH, (B, approve(ONE))], "ALL_APPROVED"),
        ):
            result = F.decide(**FACTS, comments=say(*bodies))
            self.assertEqual((result["result"], result["authorizes_deployment"]), (expected, False))
            self.assertEqual(result["head_sha"], HEAD)
        self.assertEqual([row["approved_by"] for row in result["findings"]], [[A, B], [A]])
        self.assertEqual(
            result["findings"][1],
            {
                "finding": 2,
                "id": TWO,
                "base_position": 1,
                "proposed_position": 1,
                "check": "max-p99-ms",
                "result": "REMOVED",
                "base": 400,
                "proposed": None,
                "cases": [1],
                "approved_by": [A],
                "rejected_by": [],
                "state": APPROVED,
            },
        )

    def test_what_does_not_count_is_counted(self):
        for body, author, reason in (
            ("approved by @alice", A, None),
            ("/policyholder approve", A, None),
            ("/policy findings", D, None),
            (f"Looks good\n{approve(ONE)}", A, None),
            ("/policy approve all", A, "malformed"),
            (f"{approve(ONE)} {TWO}", A, "malformed"),
            (f"> {approve(ONE)}", A, "malformed"),
            (f" {approve(ONE)}", A, "malformed"),
            (f"{approve(ONE)} ", A, "malformed"),
            (approve(ONE).upper(), A, "malformed"),
            (approve(ONE[:8]), A, "malformed"),
            (approve(ONE) + "\u2028", A, "malformed"),
            (approve(ONE), C, "not_eligible"),
            (approve(ONE), BOT, "not_eligible"),
            (approve(ids(**MOVED)[0]), A, "stale_or_unknown"),
        ):
            with self.subTest(body=body, author=author):
                result = F.decide(**FACTS | {"reviewers": [A, B, BOT]}, comments=say((author, body)))
                self.assertEqual(states(result), [PENDING, PENDING])
                self.assertEqual(result["ignored"], {name: int(name == reason) for name in F.IGNORED})
        edited = F.decide(**FACTS, comments=say((A, approve(ONE), True)))
        self.assertEqual(edited["ignored"]["edited"], 1)

    def test_the_lines_after_the_command_are_free_and_never_repeated(self):
        for end in ("\nprivate words", "\r\nprivate words", "\n" + reject(ONE)):
            result = F.decide(**FACTS, comments=say((A, approve(ONE) + end)))
            self.assertEqual(states(result), [APPROVED, PENDING])
            for private in ("private", "secret-name", "/a"):
                self.assertNotIn(private, json.dumps(result))

    def test_findings_are_rules_and_removed_endpoints(self):
        base = policy({"route": "/b"}, {"route": "/c"}, **{"max-p95-ms": 200})
        proposed = policy({"route": "/b"}, {"route": "/d"}, **{"max-p95-ms": 300})
        rows = F.decide(**FACTS | {"base_policy": base, "report": report(base, proposed)}, comments=[])["findings"]
        self.assertEqual(
            [(row["finding"], row["base_position"], row["proposed_position"], row["check"]) for row in rows],
            [(1, 2, None, None), (2, 3, 3, "max-p95-ms")],
        )
        nothing = F.decide(**FACTS | {"report": report(BASE, BASE)}, comments=say(*BOTH))
        self.assertEqual((nothing["result"], nothing["findings"]), ("NO_FINDINGS", []))
        self.assertEqual(nothing["ignored"]["stale_or_unknown"], 2)

    def test_an_id_is_the_documented_digest(self):
        text = (ROOT / "docs/proposals/finding-approvals-172.md").read_text(encoding="utf-8")
        example = json.loads(text.split("```json\n", 1)[1].split("```", 1)[0])
        digests = {name: F.hashlib.sha256(FACTS[name]).hexdigest() for name in ("base_policy", "report")}
        example |= {"head_sha": HEAD} | {f"{name}_sha256": digest for name, digest in digests.items()}
        packed = json.dumps(example, sort_keys=True, separators=(",", ":")).encode()
        self.assertEqual(ONE, F.hashlib.sha256(packed).hexdigest()[:32])

    def test_incomplete_or_oversized_facts_have_no_state(self):
        comment, = say((A, approve(ONE)))
        broken = json.loads(FACTS["report"])
        broken["findings"][0]["weakened"] = []
        k6 = json.dumps(json.loads(FACTS["report"]) | {"engine": "k6"}).encode()
        many = say(*[(D, "")] * F.MAX_COMMENTS)
        F.decide(**FACTS, comments=many * 2)
        for name, changes in {
            "the head is not among the commits": {"commits": FACTS["commits"][:1]},
            "no commits": {"commits": []},
            "a short head": {
                "pull_request": FACTS["pull_request"] | {"head_sha": HEAD[:7]},
                "commits": [FACTS["commits"][1] | {"sha": HEAD[:7]}],
            },
            "a login in the list": {"reviewers": ["alice"]},
            "a boolean in the list": {"reviewers": [True]},
            "a comment without its edits": {"comments": [{k: comment[k] for k in comment if k != "last_edited_at"}]},
            "a comment with two contents": {"comments": [comment, comment | {"body": reject(ONE)}]},
            "too many comments": {"comments": [*many, comment | {"id": 1}]},
            "a large policy": {"base_policy": b"x" * (F.MAX_POLICY + 1)},
            "a large report": {"report": b" " * F.MAX_REPORT + FACTS["report"]},
            "no report": {"report": b""},
            "a report of k6 policies": {"report": k6},
            "a relaxation without a rule": {"report": json.dumps(broken).encode()},
        }.items():
            with self.subTest(name), self.assertRaises((ValueError, KeyError, TypeError)):
                F.decide(**FACTS | {"comments": []} | changes)

    def test_an_approval_needs_an_untouched_one_of_a_reviewer(self):
        pick, seen = random.Random(172), set()
        for _ in range(500):
            bodies = [
                (pick.choice((A, B, C, D)), pick.choice((approve, reject, revoke))(pick.choice((ONE, TWO))), *edited)
                for edited in pick.choices([(), (True,)], [4, 1], k=pick.randrange(9))
            ]
            with self.subTest(bodies):
                result = F.decide(**FACTS, comments=say(*bodies))
                heard = [row for row in bodies if row[0] in (A, B)]
                self.assertEqual(states(result), states(F.decide(**FACTS, comments=say(*heard))))
                for finding in result["findings"]:
                    own = {user: [row for row in heard if row[0] == user and row[1][-32:] == finding["id"]] for user in (A, B)}
                    for user, rows in own.items():
                        approved = bool(rows) and rows[-1][1:] == (approve(finding["id"]),)
                        self.assertEqual(user in finding["approved_by"], approved)
                        if rows and rows[-1][1].startswith("/policy reject"):
                            self.assertIn(user, finding["rejected_by"])
                    seen.add(finding["state"])
        self.assertEqual(seen, {PENDING, APPROVED, REJECTED})


if __name__ == "__main__":
    unittest.main()
