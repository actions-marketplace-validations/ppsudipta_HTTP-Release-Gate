"""The layer around the decisions, against a made-up GitHub API on loopback, and the steps of the example workflow."""

import contextlib
import io
import json
import os
import re
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

import yaml

from tools import policy_approvals as P

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = yaml.safe_load((ROOT / "examples/github-policy-approvals.yml").read_text(encoding="utf-8"))
A, B, C = 11, 12, 13
OLD, HEAD, TIP = "a" * 40, "b" * 40, "c" * 40


def policy(**settings):
    return json.dumps({"port": 1, "endpoints": [{"route": "/private", "name": "private-name", **settings}]})


def commit(oid, author, committer=None):
    user = {"databaseId": author}
    return {"commit": {"oid": oid, "author": {"user": user}, "committer": committer and {"user": committer}}}


def comment(identity, author, body, edited=None, kind="User"):
    who = author and {"__typename": kind, "databaseId": author}
    return {"fullDatabaseId": str(identity), "lastEditedAt": edited, "body": body, "author": who}


class GitHub(BaseHTTPRequestHandler):
    """Answers the queries of the tool from `state`, two nodes to a page."""

    def log_message(self, *args):
        pass

    def do_POST(self):
        state = self.server.state
        call = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        given = call["variables"]
        state["asked"].append((self.headers["Authorization"], given["owner"], given["name"], given.get("number")))
        if "file" in given:
            text = state["files"].get(given["file"])
            blob = {"byteSize": len(text or ""), "isBinary": False, "isTruncated": False, "text": text}
            answer = {"object": text and blob | state["blob"]}
        elif page := re.search(r"page: (\w+)", call["query"]):
            nodes, start = state[page[1]], int(given["after"] or 0)
            more = {"hasNextPage": start + 2 < len(nodes), "endCursor": str(start + 2)}
            count = len(nodes) + state["missing"]
            answer = {"page": {"totalCount": count, "pageInfo": more, "nodes": nodes[start : start + 2]}}
            answer = {"pullRequest": answer | {"headRefOid": state["moved"] if start else HEAD}}
        else:
            branch = {"name": "main", "target": {"oid": TIP}}
            answer = {"databaseId": 1001, "defaultBranchRef": branch, "pullRequest": state["pull"]}
        body = json.dumps({"data": {"repository": answer}} | state["extra"]).encode()
        self.send_response(state["status"])
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class PolicyApprovals(unittest.TestCase):
    def setUp(self):
        self.server = HTTPServer(("127.0.0.1", 0), GitHub)
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.state = self.server.state = {
            "asked": [],
            "status": 200,
            "extra": {},
            "blob": {},
            "missing": 0,
            "moved": HEAD,
            "pull": {"state": "OPEN", "baseRefName": "main", "headRefOid": HEAD, "author": {"databaseId": C}},
            "commits": [commit(OLD, C), commit("d" * 40, None), commit(HEAD, C)],
            "comments": [],
            "files": {
                f"{TIP}:gate.yml": policy(**{"max-p99-ms": 400, "max-error-pct": 1}),
                f"{HEAD}:gate.yml": policy(**{"max-error-pct": 5}),
                f"{TIP}:.github/policy-reviewers.yml": f"reviewers:\n  - {A} # alice\n  - {B}\n",
            },
        }
        self.env = {
            "GITHUB_REPOSITORY": "example/shop",
            "GITHUB_TOKEN": "made-up",
            "GITHUB_GRAPHQL_URL": f"http://127.0.0.1:{self.server.server_port}/graphql",
            "PULL_REQUEST": "42",
        }

    def run_tool(self):
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.dict(os.environ, self.env),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = P.main()
        return code, out.getvalue(), err.getvalue()

    def findings(self):
        """The ID and the state of each row of the published table."""
        code, text, _ = self.run_tool()
        self.assertEqual(code, 0)
        rows = [line.split(" | ") for line in text.splitlines() if line.startswith("| `")]
        return text, [(row[0][3:-1], row[5]) for row in rows]

    def test_decisions_on_several_pages(self):
        text, rows = self.findings()
        self.assertTrue(text.startswith(f"### Policy decisions: pending\n\nFor commit {HEAD}.\n"))
        self.assertEqual([state for _, state in rows], ["PENDING", "PENDING"])
        one, two = [identity for identity, _ in rows]
        self.state["comments"] = [
            comment(8213712664, A, f"/policy approve {one}\nprivate reason"),
            comment(8213712665, C, f"/policy approve {two}"),
            comment(8213712666, None, "a deleted account"),
            comment(8213712667, B, f"/policy approve {two}", "2026-12-30T00:00:00Z"),
            comment(8213712668, 15, f"/policy approve {two}", kind="Bot"),
            comment(8213712669, B, f"/policy reject {two}"),
        ]
        text, rows = self.findings()
        self.assertEqual(rows, [(one, "APPROVED"), (two, "REJECTED")])
        self.assertIn("### Policy decisions: rejected\n", text)
        self.assertIn("| 1 → 1 | error-budget: looser | 1 | 5 | APPROVED | 11 | - |", text)
        self.assertIn("| 1 → 1 | max-p99-ms: removed | 400 | - | REJECTED | - | 12 |", text)
        self.assertIn("Ignored commands: 2 not eligible, 1 edited.", text)
        self.assertNotIn("private", text)
        self.assertEqual({asked[0] for asked in self.state["asked"]}, {"Bearer made-up"})
        self.assertEqual(
            {asked[1:] for asked in self.state["asked"]} - {("example", "shop", None)}, {("example", "shop", 42)}
        )

    def test_the_author_of_an_earlier_commit_does_not_count(self):
        self.state["commits"][0] = commit(OLD, C, {"databaseId": A})
        one = self.findings()[1][0][0]
        self.state["comments"] = [comment(1, A, f"/policy approve {one}")]
        self.assertEqual(self.findings()[1][0], (one, "PENDING"))

    def test_no_finding(self):
        self.state["files"][f"{HEAD}:gate.yml"] = self.state["files"][f"{TIP}:gate.yml"]
        text, rows = self.findings()
        self.assertEqual(rows, [])
        self.assertIn("### Policy decisions: no findings\n", text)
        self.assertNotIn("/policy approve", text)

    def test_without_every_fact_there_is_no_state(self):
        pull, files, many = self.state["pull"], self.state["files"], [comment(i, C, "text") for i in range(1, 5)]
        list_of_reviewers = f"{TIP}:.github/policy-reviewers.yml"
        for name, change in {
            "an error of the server": {"status": 502},
            "a partial answer": {"extra": {"errors": [{"message": "private"}]}},
            "a missing comment": {"missing": 1},
            "too many comments": {"comments": many, "missing": 5000},
            "a push while it reads": {"comments": many, "moved": "e" * 40},
            "a merged pull request": {"pull": pull | {"state": "MERGED"}},
            "another target branch": {"pull": pull | {"baseRefName": "release"}},
            "a cut file": {"blob": {"isTruncated": True}},
            "a binary file": {"blob": {"isBinary": True}},
            "a large file": {"blob": {"byteSize": 65537}},
            "no policy in the head commit": {"files": files | {f"{HEAD}:gate.yml": None}},
            "an invalid policy": {"files": files | {f"{HEAD}:gate.yml": "port: private\n"}},
            "no list of reviewers": {"files": files | {list_of_reviewers: None}},
            "an empty list": {"files": files | {list_of_reviewers: "reviewers: []\n"}},
            "a login in the list": {"files": files | {list_of_reviewers: "reviewers: [private]\n"}},
            "another key": {"files": files | {list_of_reviewers: "reviewers: [1]\nteams: [private]\n"}},
        }.items():
            with self.subTest(name), mock.patch.dict(self.state, change):
                code, out, err = self.run_tool()
                self.assertEqual((code, out), (2, ""))
                self.assertRegex(err, r"\ANo state: .+\n\Z")
                self.assertNotIn("private", err)


@unittest.skipIf(os.name == "nt", "the jobs run on Linux")
class Workflow(unittest.TestCase):
    def run_step(self, job, **commands):
        """Run the last step of a job with stand-ins for the programs that it calls."""
        with tempfile.TemporaryDirectory() as work:
            for name, script in commands.items():
                Path(work, name).write_text(f"#!/bin/sh\n{script}\n")
                Path(work, name).chmod(0o755)
            env = {
                "PATH": f"{work}:{os.environ['PATH']}",
                "RUNNER_TEMP": work,
                "GITHUB_OUTPUT": f"{work}/output",
                "GITHUB_STEP_SUMMARY": f"{work}/summary",
                "GITHUB_REPOSITORY": "example/shop",
                "GITHUB_RUN_ID": "7",
                "PULL_REQUEST": "42",
                "TEXT": os.environ.get("TEXT", ""),
            }
            run = subprocess.run(
                ["bash", "-e", "-c", WORKFLOW["jobs"][job]["steps"][-1]["run"]],
                check=False,
                env=env,
                capture_output=True,
                text=True,
            )
            files = [Path(work, name) for name in ("output", "summary")]
            return run.returncode, run.stdout, *[file.read_text() if file.exists() else "" for file in files]

    def test_the_text_goes_to_the_next_job_only_with_a_state(self):
        self.assertEqual(
            self.run_step("decide", python3='echo "$@"; echo "| a |"'),
            (
                0,
                "",
                "text<<END_OF_DECISIONS\n-m tools.policy_approvals\n| a |\nEND_OF_DECISIONS\n",
                "-m tools.policy_approvals\n| a |\n",
            ),
        )
        self.assertEqual(self.run_step("decide", python3="echo part; exit 2"), (2, "", "", ""))

    def test_a_missing_state_is_published_too(self):
        show = 'printf "%s\\n" "$@"'
        with mock.patch.dict(os.environ, {"TEXT": "### $(touch x) `id`\n@file"}):
            code, out, *_ = self.run_step("publish", gh=show)
        self.assertEqual(code, 0)
        self.assertIn("repos/example/shop/issues/42/comments\n-f\nbody=### $(touch x) `id`\n@file\n", out)
        out = self.run_step("publish", gh=show)[1]
        self.assertIn("body=### Policy decisions: not possible. No finding counts as approved.", out)

    def test_only_the_job_without_policies_can_write(self):
        jobs = WORKFLOW["jobs"]
        self.assertEqual(WORKFLOW["permissions"], {})
        self.assertEqual(jobs["decide"]["permissions"], {"contents": "read", "pull-requests": "read"})
        self.assertEqual(jobs["publish"]["permissions"], {"pull-requests": "write"})
        self.assertEqual(list(WORKFLOW[True]), ["issue_comment"])  # YAML 1.1 reads the key `on` as true.
        self.assertIn(" ".join(jobs["decide"]["if"].split()), " ".join(WORKFLOW["concurrency"]["group"].split()))


if __name__ == "__main__":
    unittest.main()
