"""Run the workflow against synthetic GitHub responses without a token or network."""
import json
import os
import runpy
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml


def script(name):
    path = Path(__file__).resolve().parents[1] / ".github/workflows" / (name + ".yml")
    job = next(iter(yaml.load(path.read_text(), Loader=yaml.BaseLoader)["jobs"].values()))
    return job["steps"][0]["run"]


class DigestTests(unittest.TestCase):
    def test_threshold_and_flags(self):
        code = script("maintainer-digest").split("\n", 1)[1].rsplit("\nPY", 1)[0]
        for count in (9, 10):
            issue = {"number": 1, "updatedAt": "2020-01-01T00:00:00Z",
                         "comments": {"nodes": [{"author": {"login": "tester"}, "bodyText": "/assign"}]}}
            free = dict(issue, assignees={"totalCount": 0})
            assigned = dict(issue, assignees={"totalCount": 1})
            pr = dict(issue, mergeable="CONFLICTING", isDraft=False, reviewDecision=None)
            external = {"repository": {"isPrivate": False, "nameWithOwner": "example/demo"},
                            "url": "https://github.com/example/demo/pull/1", "mergedAt": "2099-01-01T00:00:00Z",
                            "reviews": {"nodes": [{"submittedAt": "2099-01-01T00:00:00Z", "author": {"__typename": "Bot"}}]}}

            def page(key, nodes, more=False):
                data = {key: {"nodes": nodes, "pageInfo": {"hasNextPage": more, "endCursor": "next"}}}
                return subprocess.CompletedProcess([], 0, json.dumps({"data": data}))

            responses = [subprocess.CompletedProcess([], 1), page("issues", [assigned], True),
                         page("issues", [free] * count), page("pullRequests", [pr]), page("search", [external])]
            with tempfile.TemporaryDirectory() as directory:
                summary = Path(directory) / "summary"
                with patch.dict(os.environ, GITHUB_STEP_SUMMARY=str(summary)), patch("time.sleep"), \
                        patch("subprocess.run", side_effect=responses):
                    program = Path(directory) / "digest.py"
                    program.write_text(code)
                    runpy.run_path(str(program))
                result = summary.read_text()
            self.assertEqual("Below 10" in result, count < 10)
            for label in ("CONFLICTING", "assignment requested", "inactive", "merged"):
                self.assertIn(label, result)
            self.assertNotIn("human approval", result)

    @unittest.skipUnless(os.name == "posix", "GitHub job uses Bash on Ubuntu")
    def test_welcome(self):
        body = script("issue-welcome")
        fake = """gh() {
          case "$*" in
            *--method*) echo "$first_issue" ;;
            *--silent*) echo posted ;;
            *) echo "$eligible" ;;
          esac
        }
        """
        for first, eligible, expected in [("5", "new-user", "posted"), ("4", "new-user", ""), ("5", "", "")]:
            env = {"GITHUB_REPOSITORY": "owner/demo", "NUMBER": "5", "REPORTER": "new-user",
                       "first_issue": first, "eligible": eligible}
            out = subprocess.check_output(["bash", "-c", fake + body], env=env, text=True)
            self.assertEqual(out.strip(), expected)
