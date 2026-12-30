"""Offline coverage for triage, issue replies and reminder suppression."""
import json
import os
import runpy
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1] / ".github"


def job(name):
    workflow = yaml.load((ROOT / "workflows/contributor-help.yml").read_text(), Loader=yaml.BaseLoader)
    run = workflow["jobs"][name]["steps"][0]["run"]
    return run.split("\n", 1)[1].rsplit("\nPY", 1)[0]


class TriageTests(unittest.TestCase):
    def setUp(self):
        self.code = runpy.run_path(str(ROOT / "triage.py"))

    def test_baseline_and_changes(self):
        delta = self.code["delta"]
        old = {"run": 12, "start": "before", "issues": {"1": ["old", 0], "2": ["old", 1]},
               "prs": {"3": {"head": "A", "flags": ["draft"]}}}
        self.assertIsNone(delta(old, None)["since"])
        self.assertEqual(delta(old, old)["issues"], [])
        self.assertFalse(delta(old, old)["prs"]["3"]["changed"])
        new = deepcopy(old)
        del new["issues"]["2"]
        new["issues"]["1"][1] = 1
        new["prs"]["3"]["head"] = "B"
        result = delta(new, old)
        self.assertEqual(result["issues"], [1])
        self.assertEqual(result["gone_issues"], ["2"])
        self.assertEqual(result["unassigned"], 0)
        self.assertTrue(result["prs"]["3"]["changed"])

    def test_flags(self):
        empty = {"nodes": [], "totalCount": 0}
        item = {"headRefOid": "A", "baseRefOid": "B", "baseRefName": "main", "mergeable": "CONFLICTING",
                "isDraft": True, "reviewDecision": "CHANGES_REQUESTED", "reviews": empty,
                "files": {"totalCount": 1, "nodes": [{"path": ".github/workflows/test.yml"}]},
                "reviewThreads": {"totalCount": 1, "nodes": [{"isResolved": False, "comments": empty}]},
                "commits": {"nodes": [{"commit": {"statusCheckRollup": {"state": "FAILURE"}}}]}}
        result = self.code["classify"](item)
        self.assertEqual(set(result["flags"]), {"draft", "owner", "CONFLICTING", "unresolved",
                                                 "CHANGES_REQUESTED", "CI_FAILURE"})
        self.assertNotIn("test.yml", str(result))

    def test_previous_successful_log(self):
        previous = self.code["previous"]
        now = self.code["dt"].datetime.fromisoformat("2026-12-31T00:00:00+00:00")
        runs = {"workflow_runs": [{"event": "schedule", "head_branch": "main", "id": 1,
                                   "created_at": "2026-12-28T00:00:00Z"}]}
        jobs = {"jobs": [{"name": "queue", "conclusion": "success", "id": 5}]}
        snapshot = {"run": 1, "issues": {}, "prs": {}, "start": "2026-12-28T00:01:00Z"}
        for log, expected in [("missing", None), ("date HRG_SNAPSHOT_V1 " + json.dumps(snapshot), snapshot)]:
            with patch.dict(previous.__globals__, get=unittest.mock.Mock(side_effect=[runs, jobs, log])):
                self.assertEqual(previous(now), expected)


class HelpTests(unittest.TestCase):
    def test_faq(self):
        with tempfile.TemporaryDirectory() as tmp:
            program = Path(tmp) / "faq.py"
            program.write_text(job("faq"))
            path = Path(tmp) / "event"
            for command in ("/help", "/docs", "/setup", "/test", "/contribute", "/certificate", "/roadmap",
                            "/help @other", "/merge"):
                comment = {"id": 8, "user": {"id": 1}, "body": command, "updated_at": "day", "created_at": "day"}
                issue = {"number": 1, "state": "open", "locked": False}
                path.write_text(json.dumps({"comment": comment, "issue": issue}))
                with patch.dict(os.environ, GITHUB_EVENT_PATH=str(path)), patch(
                        "subprocess.check_output", side_effect=[json.dumps(comment), json.dumps(issue)]), patch(
                        "subprocess.run") as post:
                    if command in ("/merge", "/help @other"):
                        with self.assertRaises(SystemExit):
                            runpy.run_path(str(program))
                        post.assert_not_called()
                    else:
                        runpy.run_path(str(program))
                        post.assert_called_once()
                        self.assertIn("hrg-faq:8", str(post.call_args))

    def test_reminder(self):
        with tempfile.TemporaryDirectory() as tmp:
            program = Path(tmp) / "reminders.py"
            program.write_text(job("reminders"))
            remind = runpy.run_path(str(program))["remind"]
        user = {"id": 1, "type": "User", "login": "sample"}
        item = {"state": "open", "number": 9, "locked": False, "updated_at": "2020", "comments": 0,
                "assignees": [user], "labels": [{"name": "help wanted"}]}
        history = [{"id": 7, "event": "assigned", "assignee": user, "created_at": "2020"}]
        result = {"data": {"repository": {"issue": {"closedByPullRequestsReferences": {"totalCount": 0}}}}}
        repeat = [{"user": {"login": "github-actions[bot]"}, "body": "<!-- hrg-check-in:7 -->"}]
        with patch("subprocess.run") as post, patch("subprocess.check_output", side_effect=[
                json.dumps(v) for v in (history, [], result, item, history, repeat, [{"event": "connected"}])]):
            self.assertTrue(remind(item))
            self.assertFalse(remind({**item, "comments": 1}))
            self.assertFalse(remind(item))
            self.assertFalse(remind({**item, "updated_at": "2099"}))
            self.assertFalse(remind({**item, "assignees": []}))
            post.assert_called_once()
