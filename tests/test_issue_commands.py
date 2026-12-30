"""Exercise the issue command job with an in-memory GitHub substitute."""
import runpy
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock, patch

import yaml


class IssueCommands(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[1] / ".github/workflows/issue-commands.yml"
        workflow = yaml.load(path.read_text(), Loader=yaml.BaseLoader)
        run = workflow["jobs"]["command"]["steps"][0]["run"]
        with tempfile.TemporaryDirectory() as directory:
            script = Path(directory) / "command.py"
            script.write_text(run.split("\n", 1)[1].rsplit("\nPY", 1)[0])
            with patch("subprocess.run", side_effect=AssertionError("Unexpected network call")):
                self.handle = runpy.run_path(str(script))["handle"]
        self.user = {"id": 7, "login": "volunteer", "type": "User"}
        self.other = {"id": 9, "login": "other", "type": "User"}
        self.comment = {"id": 12, "body": "/claim", "user": self.user, "created_at": "2026", "updated_at": "2026"}
        self.issue = {"number": 3, "assignees": [], "state": "open", "locked": False,
                      "comments": 1, "labels": [{"name": "help wanted"}]}
        self.event = {"issue": deepcopy(self.issue), "comment": self.comment, "sender": self.user}
        self.live = [deepcopy(self.comment)]
        self.timeline = []
        self.linked = 0
        self.writes = []
        self.handle.__globals__["api"] = self.api

    def api(self, path, method="GET", **data):
        if path == "graphql":
            return {"data": {"repository": {"issue": {"closedByPullRequestsReferences": {"totalCount": self.linked}}}}}
        if method != "GET":
            self.writes.append((method, data))
            if path.endswith("/assignees"):
                self.issue["assignees"] = [self.user] if method == "POST" else []
        elif "/timeline?" in path:
            return self.timeline
        elif "/comments?" in path:
            return self.live
        else:
            return self.issue

    def test_claim(self):
        self.handle(self.event)
        self.assertEqual(self.writes[0], ("POST", {"assignees": ["volunteer"]}))
        self.assertIn("@volunteer", self.writes[1][1]["body"])
        self.handle(self.event)
        self.assertEqual(len(self.writes), 2)

    def test_prior_interest_and_edits(self):
        self.issue["comments"] = 2
        for body in ("/assign", "I can do this"):
            self.live = [{**self.comment, "user": self.other, "body": body}, self.comment]
            self.handle(self.event)
        self.issue["comments"] = 1
        self.live = [{**self.comment, "updated_at": "2027"}]
        self.handle(self.event)
        self.assertFalse(self.writes)

    def test_linked_or_ineligible(self):
        self.linked = 1
        self.handle(self.event)
        self.linked = 0
        self.timeline = [{"event": "cross-referenced"}]
        self.handle(self.event)
        self.timeline = []
        for fields in ({"locked": True}, {"state": "closed"}, {"pull_request": {}}, {"assignees": [self.other]},
                       {"labels": []}, {"labels": [{"name": "help wanted"}, {"name": "priority: deferred"}]}):
            with patch.dict(self.issue, fields):
                self.handle(self.event)
        self.assertFalse(self.writes)

    def test_roadmap_mentions_are_not_claims(self):
        self.timeline = [{"event": "cross-referenced", "source": {"issue": {"state": "open"}}},
                         {"event": "cross-referenced", "source": {"issue": {"pull_request": {}, "state": "closed"}}}]
        self.live[0]["body"] = self.comment["body"] = "/assign"
        self.handle(self.event)
        self.assertEqual(len(self.writes), 2)

    def test_active_pr_reference(self):
        self.timeline = [{"event": "cross-referenced", "source": {"issue": {"pull_request": {}, "state": "open"}}}]
        self.handle(self.event)
        self.assertFalse(self.writes)

    def test_self_release_only(self):
        self.comment["body"] = "/unassign"
        self.live = [self.comment]
        for user in (self.other, self.user):
            self.event["issue"]["assignees"] = self.issue["assignees"] = [user]
            self.handle(self.event)
        self.assertEqual(len(self.writes), 2)
        self.assertEqual(self.writes[0], ("DELETE", {"assignees": ["volunteer"]}))

    def test_api_error_stops_before_write(self):
        self.handle.__globals__["api"] = Mock(side_effect=RuntimeError)
        with self.assertRaises(RuntimeError):
            self.handle(self.event)
        self.assertFalse(self.writes)
