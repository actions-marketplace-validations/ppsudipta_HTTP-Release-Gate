"""Run the script of the GitLab policy review example in a temporary Git repository."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
JOB = yaml.safe_load((ROOT / "examples/gitlab-policy-review.yml").read_text(encoding="utf-8"))["policy-review"]
POLICIES = ROOT / "examples/policy-review"
BASE, WEAKER = ((POLICIES / name).read_text(encoding="utf-8") for name in ("base.yml", "change.yml"))


@unittest.skipIf(os.name == "nt", "the job runs in a Linux container")
class GitLabPolicyReview(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.repo, tools = Path(work.name) / "repo", Path(work.name) / "tools"
        self.repo.mkdir()
        tools.mkdir()
        command = tools / "http-release-gate"
        command.write_text(f'#!/bin/sh\nexec "{sys.executable}" -m http_release_gate.cli "$@"\n')
        command.chmod(0o755)
        self.env = {
            "PATH": f"{tools}:{os.environ['PATH']}",
            "PYTHONPATH": str(ROOT),
            "TMPDIR": work.name,
            "HOME": work.name,
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        self.git("init", "-q")

    def git(self, *args):
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
        run = subprocess.run(
            ["git", *identity, *args], cwd=self.repo, env=self.env, check=True, capture_output=True, text=True
        )
        return run.stdout.strip()

    def commit(self, policy):
        """A commit with this text as gate.yml, a link as gate.yml for a Path, or without the file for None."""
        path = self.repo / "gate.yml"
        path.unlink(missing_ok=True)
        if isinstance(policy, Path):
            path.symlink_to(policy)
        elif policy is not None:
            path.write_text(policy)
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", "policy")
        return self.git("rev-parse", "HEAD")

    def review(self, base, proposed, **variables):
        shas = {"CI_MERGE_REQUEST_DIFF_BASE_SHA": self.commit(base), "CI_COMMIT_SHA": self.commit(proposed)}
        # What is in the working tree must not matter.
        (self.repo / "gate.yml").unlink(missing_ok=True)
        script = "\n".join(JOB["script"])
        run = subprocess.run(
            ["bash", "-c", script],
            check=False,
            cwd=self.repo,
            env=self.env | shas | variables,
            capture_output=True,
            text=True,
        )
        report = self.repo / "policy-review.json"
        return run.returncode, report.read_text() if report.exists() else "", run.stdout + run.stderr

    def test_findings_and_controls(self):
        for base, proposed, code, result in (
            (BASE, WEAKER, 1, "REVIEW"),
            (WEAKER, BASE, 0, "NO_RELAXATION_FOUND"),
            (BASE, BASE + "# a comment\n", 0, "NO_RELAXATION_FOUND"),
        ):
            with self.subTest(result=result, code=code):
                status, report, log = self.review(base, proposed)
                self.assertEqual((status, json.loads(report)["review"]), (code, result))
                self.assertIn(report.strip(), log)
                self.assertNotIn("checkout", report)

    def test_what_cannot_be_reviewed_is_no_finding(self):
        outside = self.repo.parent / "outside.yml"
        outside.write_text(WEAKER)
        for base, proposed in ((BASE, "port: HIDDEN\n"), (BASE, None), (None, BASE), (BASE, outside)):
            with self.subTest(base=base, proposed=proposed):
                status, report, log = self.review(base, proposed)
                self.assertGreater(status, 1)
                self.assertEqual(report, "")
                self.assertNotIn("HIDDEN", log)
        self.assertEqual(self.review(BASE, WEAKER, CI_MERGE_REQUEST_DIFF_BASE_SHA="")[0], 2)

    def test_merged_results_pipelines_compare_with_the_target_branch(self):
        target = self.commit(WEAKER)
        self.assertEqual(self.review(BASE, WEAKER, CI_MERGE_REQUEST_TARGET_BRANCH_SHA=target)[0], 0)

    def test_only_a_finding_may_fail_without_failing_the_pipeline(self):
        self.assertEqual(JOB["allow_failure"], {"exit_codes": [1]})
        self.assertEqual(JOB["artifacts"]["when"], "always")
        for line in JOB["before_script"]:
            if "gate/bin/pip" in line or "venv" in line:
                self.assertTrue(line.endswith("|| exit 2"), line)


if __name__ == "__main__":
    unittest.main()
