"""Run the review step of the GitHub policy review example in a temporary Git repository."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = yaml.safe_load((ROOT / "examples/github-policy-review.yml").read_text(encoding="utf-8"))
STEP = WORKFLOW["jobs"]["policy-review"]["steps"][-1]
POLICIES = ROOT / "examples/policy-review"
BASE, WEAKER = ((POLICIES / name).read_text(encoding="utf-8") for name in ("base.yml", "change.yml"))


@unittest.skipIf(os.name == "nt", "the job runs on Linux")
class GitHubPolicyReview(unittest.TestCase):
    def review(self, base, proposed):
        """Exit code and job summary for two commits with these texts as gate.yml, or without the file for None."""
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            repo, command, summary = work / "repo", work / "http-release-gate", work / "job.md"
            repo.mkdir()
            command.write_text(f'#!/bin/sh\nexec "{sys.executable}" -m http_release_gate.cli "$@"\n')
            command.chmod(0o755)
            env = {
                "PATH": f"{work}:{os.environ['PATH']}",
                "PYTHONPATH": str(ROOT),
                "HOME": temp,
                "RUNNER_TEMP": temp,
                "GITHUB_STEP_SUMMARY": str(summary),
                "GIT_CONFIG_NOSYSTEM": "1",
            }

            def git(*args):
                identity = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
                run = subprocess.run(
                    ["git", *identity, *args], cwd=repo, env=env, check=True, capture_output=True, text=True
                )
                return run.stdout.strip()

            git("init", "-q")
            for name, policy in (("BASE", base), ("PROPOSED", proposed)):
                (repo / "gate.yml").unlink(missing_ok=True)
                if policy is not None:
                    (repo / "gate.yml").write_text(policy)
                git("add", "-A")
                git("commit", "-q", "--allow-empty", "-m", "policy")
                env[name] = git("rev-parse", "HEAD")
            run = subprocess.run(["bash", "-e", "-c", STEP["run"]], check=False, cwd=repo, env=env, capture_output=True)
            return run.returncode, summary.read_text(encoding="utf-8") if summary.exists() else ""

    def test_exit_codes_and_summaries(self):
        for base, proposed, code, text in (
            (BASE, WEAKER, 1, "### Policy review: REVIEW\n"),
            (WEAKER, BASE, 0, "### Policy review: no relaxation found\n"),
            (BASE, "port: HIDDEN\n", 2, "### Policy review: not possible."),
        ):
            with self.subTest(code=code):
                status, summary = self.review(base, proposed)
                self.assertEqual(status, code)
                self.assertIn(text, summary)
                self.assertNotIn("HIDDEN", summary)
                self.assertNotIn("/checkout", summary)

    def test_a_missing_policy_fails_and_is_no_finding(self):
        for base, proposed in ((None, BASE), (BASE, None)):
            self.assertEqual(self.review(base, proposed), (2, ""))

    def test_the_workflow_can_only_read(self):
        self.assertEqual(WORKFLOW["permissions"], {"contents": "read"})
        self.assertNotIn("permissions", WORKFLOW["jobs"]["policy-review"])


if __name__ == "__main__":
    unittest.main()
