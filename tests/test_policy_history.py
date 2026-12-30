"""`review history`: two policies on recorded runs of several releases, and the example workflow for it."""

import contextlib
import copy
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml
from jsonschema import Draft202012Validator

from http_release_gate import history as H
from http_release_gate import review as R

ROOT = Path(__file__).resolve().parents[1]
D = ROOT / "examples" / "policy-review"
RUNS = D / "history"
MAIN, PR, KEEP = (D / name for name in ("main.json", "pr.json", "keep-p99.json"))
SCHEMA = json.loads((ROOT / "docs/policy-history-v1.schema.json").read_text(encoding="utf-8"))
WORKFLOW = yaml.safe_load((ROOT / "examples/github-policy-history.yml").read_text(encoding="utf-8"))
RELEASES = ["2026-12-01", "2026-12-08", "2026-12-15", "2026-12-22"]


class PolicyHistoryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name)
        self.runs = json.loads((RUNS / "history.json").read_text(encoding="utf-8"))["runs"]

    def replay(self, history, *options, base=MAIN, proposed=PR, folder=RUNS):
        """Exit code, standard output and standard error."""
        if type(history) is list:
            history = {"version": 1, "runs": history}
        if not isinstance(history, Path):
            text = history if type(history) is str else json.dumps(history)
            history = self.tmp / "history.json"
            history.write_text(text, encoding="utf-8")
        args = ["history", base, proposed, "--manifest", history, "--check", "checkout-smoke", "--evidence", folder]
        return self.main(*args, *options)

    def main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = R.main(list(map(str, args)))
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def report(self, history, **options):
        code, out, _ = self.replay(history, "--format", "json-v1", **options)
        report = json.loads(out)
        Draft202012Validator(SCHEMA).validate(report)
        return code, report

    def evidence(self, release, change):
        """A copy of the recorded runs in which `change` edited the bytes of one, and the hash of the edited bytes."""
        folder = self.tmp / "runs"
        shutil.copytree(RUNS, folder, dirs_exist_ok=True)
        file = folder / f"{release}.ndjson"
        file.write_bytes(change(file.read_bytes()))
        return folder, hashlib.sha256(file.read_bytes()).hexdigest()

    def test_each_run_has_both_decisions(self):
        with mock.patch("socket.socket", side_effect=AssertionError):
            code, report = self.report(RUNS / "history.json")
        self.assertEqual((code, report["review"], report["authorizes_deployment"]), (1, "REVIEW", False))
        self.assertEqual(report["totals"], {"newly_accepted": 1, "newly_blocked": 1, "same_decision": 1, "invalid": 0})
        self.assertEqual(
            [
                (row["release"], row["change"], row["base"]["violated"], row["proposed"]["violated"])
                for row in report["runs"]
            ],
            [
                ("2026-12-01", "NEWLY_ACCEPTED", ["p(99)<=400 ms"], []),
                ("2026-12-08", "NEWLY_BLOCKED", [], ["p(95)<=200 ms"]),
                ("2026-12-15", "SAME_DECISION", [], []),
            ],
        )
        self.assertEqual(report["runs"][0]["restorations"], ["p(99)<=400 ms"])

    def test_a_run_is_judged_as_a_review_of_it_alone(self):
        _, report = self.report(RUNS / "history.json")
        for run, row in zip(self.runs, report["runs"]):
            file = self.tmp / "manifest.json"
            file.write_text(json.dumps(run["manifest"]), encoding="utf-8")
            args = ("--count", 20, "--evidence", RUNS / f"{run['release']}.ndjson", "--manifest", file)
            _, out, _ = self.main("k6", MAIN, PR, *args, "--check", "checkout-smoke", "--format", "json-v1")
            alone = json.loads(out)["findings"][0]["recorded"]
            self.assertEqual(alone.pop("provenance"), {"status": "NOT_REQUESTED"})
            self.assertEqual(alone, {"check": "checkout-smoke"} | {key: row[key] for key in alone if key != "check"})

    def test_no_run_is_accepted_by_the_new_policy_alone(self):
        for base, proposed in ((MAIN, KEEP), (MAIN, MAIN)):
            code, report = self.report(RUNS / "history.json", base=base, proposed=proposed)
            self.assertEqual((code, report["review"]), (0, "NO_RELAXATION_FOUND"))

    def test_an_invalid_run_is_neither_a_decision_nor_unchanged(self):
        # All the other runs agree, so without the invalid one this would be exit 0.
        for proposed in (PR, MAIN):
            code, report = self.report(RUNS / "mixed-up.json", proposed=proposed)
            self.assertEqual((code, report["review"], report["totals"]["invalid"]), (2, "INCOMPLETE", 1))
            self.assertEqual([row["release"] for row in report["runs"]], RELEASES)
            last = report["runs"][-1]
            self.assertEqual((last["change"], last["problem"], last["base"]), ("INVALID", "hash_mismatch", None))
            self.assertEqual(sum(report["totals"].values()), 4)
        # The file is a complete run with the right number of requests: only its hash is wrong.
        self.assertEqual(len(R.observations(RUNS / "2026-12-22.ndjson", 20)[0]), 20)

    def test_why_a_run_is_invalid(self):
        release = "2026-12-15"
        lines = (RUNS / f"{release}.ndjson").read_bytes().splitlines(keepends=True)
        for name, change, listed, problem in (
            ("another hash", lambda raw: raw + b" ", False, "hash_mismatch"),
            ("a cut line", lambda raw: raw[:-9], True, "invalid_evidence"),
            ("a request less", lambda raw: b"".join(lines[:-2]), True, "invalid_evidence"),
            ("not text", lambda raw: b"\xff", True, "invalid_evidence"),
        ):
            with self.subTest(name):
                folder, digest = self.evidence(release, change)
                runs = copy.deepcopy(self.runs)
                if listed:
                    runs[2]["manifest"]["sha256"] = digest
                code, report = self.report(runs, folder=folder)
                self.assertEqual((code, report["runs"][2]["problem"]), (2, problem))
                self.assertEqual(
                    report["totals"], {"newly_accepted": 1, "newly_blocked": 1, "same_decision": 0, "invalid": 1}
                )
        code, report = self.report(self.runs, folder=self.tmp / "nowhere")
        self.assertEqual((code, {row["problem"] for row in report["runs"]}), (2, {"missing_evidence"}))

    def test_two_runs_of_the_history_cannot_change_places(self):
        folder, _ = self.evidence("2026-12-01", lambda _: (RUNS / "2026-12-15.ndjson").read_bytes())
        shutil.copy(RUNS / "2026-12-01.ndjson", folder / "2026-12-15.ndjson")
        _, report = self.report(self.runs, folder=folder)
        self.assertEqual([row["problem"] for row in report["runs"]], ["hash_mismatch", None, "hash_mismatch"])

    def test_an_unusable_history_has_no_report(self):
        run = self.runs[0]

        def changed(**fields):
            return {"release": run["release"], "manifest": run["manifest"] | fields}

        broken = {
            "not JSON": "HIDDEN",
            "no runs": [],
            "another version": {"version": 2, "runs": self.runs},
            "another field": {"version": 1, "runs": self.runs, "url": "HIDDEN"},
            "a field in a run": [run | {"url": "HIDDEN"}],
            "no manifest": [{"release": "a"}],
            "a path": [run | {"release": "../HIDDEN"}],
            "a URL": [run | {"release": "https://HIDDEN/"}],
            "a release twice": [run, {"release": run["release"], "manifest": self.runs[1]["manifest"]}],
            "a run twice": [run, run | {"release": "HIDDEN"}],
            "another check": [changed(check="HIDDEN")],
            "no requests": [changed(count=0)],
            "too many requests": [changed(count=10001)],
            "another hash form": [changed(sha256="HIDDEN")],
        }
        with mock.patch.object(H, "observations", side_effect=AssertionError):
            for name, history in broken.items():
                with self.subTest(name):
                    code, out, err = self.replay(history)
                    self.assertEqual((code, out), (2, ""))
                    self.assertNotIn("HIDDEN", err)
            for policy in ("[]", '{"thresholds": {"http_req_duration{name:HIDDEN}": ["p(95)<=1"]}}'):
                file = self.tmp / "policy.json"
                file.write_text(policy, encoding="utf-8")
                code, out, err = self.replay(self.runs, proposed=file)
                self.assertEqual((code, out), (2, ""))
                self.assertNotIn("HIDDEN", err)

    def test_the_limits_are_exact(self):
        size = sum((RUNS / f"{run['release']}.ndjson").stat().st_size for run in self.runs)
        for name, limit in (("MAX_RUNS", 3), ("MAX_REQUESTS", 60), ("MAX_TOTAL", size)):
            for value, status in ((limit, 1), (limit - 1, 2)):
                with self.subTest(name, value=value), mock.patch.object(H, name, value):
                    code, out, _ = self.replay(self.runs)
                    self.assertEqual((code, bool(out)), (status, status == 1))

    def test_options_of_the_other_modes_are_refused(self):
        for options in (("--json",), ("--count", 20), ("--group", "checkout=20")):
            with self.subTest(options=options):
                self.assertEqual(self.replay(RUNS / "history.json", *options)[:2], (2, ""))
        needed = {"--manifest": RUNS / "history.json", "--check": "checkout-smoke", "--evidence": RUNS}
        for left_out in needed:
            with self.subTest(left_out=left_out):
                options = [part for name, value in needed.items() if name != left_out for part in (name, value)]
                self.assertEqual(self.main("history", MAIN, PR, *options)[:2], (2, ""))

    def test_text_and_summary(self):
        code, out, _ = self.replay(RUNS / "mixed-up.json")
        self.assertEqual(code, 2)
        for text in (
            "INCOMPLETE | k6 | 4 recorded runs of checkout-smoke",
            "2026-12-01 | NEWLY_ACCEPTED\n  base     BLOCK",
            "Restore only p(99)<=400 ms",
            "2026-12-22 | INVALID | the evidence has another hash than the manifest\n",
            "Runs: 1 newly accepted, 1 newly blocked, 1 same decision, 1 invalid.",
        ):
            self.assertIn(text, out)
        for history, status, headline in (("history.json", 1, "REVIEW"), ("mixed-up.json", 2, "incomplete")):
            code, out, _ = self.replay(RUNS / history, "--markdown")
            self.assertEqual((code, out.splitlines()[0]), (status, f"### Policy replay: {headline}"))
            self.assertIn("| `2026-12-01` | newly accepted | BLOCK: p(99)<=400 ms | PASS | 0/20 |", out)
            self.assertIn("- `2026-12-01`: restoring only `p(99)<=400 ms` blocks it.", out)
            self.assertEqual("| `2026-12-22` | invalid |" in out, status == 2)
            self.assertNotIn("ynthetic", out)

    def test_no_tag_or_path_is_printed(self):
        folder, digest = self.evidence(
            "2026-12-01", lambda raw: raw.replace(b'"tags":{}', b'"tags":{"url":"http://marker.invalid/?marker=1"}')
        )
        folder = folder.rename(self.tmp / "marker")
        self.runs[0]["manifest"]["sha256"] = digest
        self.runs[1]["manifest"]["sha256"] = "0" * 64
        for options in ((), ("--markdown",), ("--format", "json-v1")):
            code, out, err = self.replay(self.runs, *options, folder=folder)
            self.assertEqual((code, err), (2, ""))
            self.assertIn("2026-12-01", out)
            self.assertNotIn("marker", out)

    def test_the_schema_lists_every_field_and_requires_it(self):
        Draft202012Validator.check_schema(SCHEMA)
        validator = Draft202012Validator(SCHEMA)
        _, report = self.report(RUNS / "mixed-up.json")

        def places(node, path=()):
            if isinstance(node, dict):
                yield path
            for key, child in (
                node.items() if isinstance(node, dict) else enumerate(node) if isinstance(node, list) else ()
            ):
                yield from places(child, (*path, key))

        for path in places(report):
            node = report
            for key in path:
                node = node[key]
            for field in (*node, "undocumented"):
                changed = target = copy.deepcopy(report)
                for key in path:
                    target = target[key]
                if field in target:
                    del target[field]
                else:
                    target[field] = 1
                with self.subTest(path=path, field=field):
                    self.assertFalse(validator.is_valid(changed))
        for wrong in ({"change": "SAME_DECISION"}, {"problem": None}):
            changed = copy.deepcopy(report)
            changed["runs"][-1] |= wrong
            self.assertFalse(validator.is_valid(changed))


@unittest.skipIf(os.name == "nt", "the job runs on Linux")
class HistoryWorkflowTests(unittest.TestCase):
    def job(self, base, proposed):
        """Exit code and job summary for two commits with these files in policy/."""
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            repo, command, summary = work / "repo", work / "http-release-gate", work / "job.md"
            (repo / "policy").mkdir(parents=True)
            shutil.copytree(RUNS, work / "k6-history")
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
            for name, files in (("BASE", base), ("PROPOSED", proposed)):
                for file, source in files.items():
                    shutil.copy(source, repo / "policy" / file)
                git("add", "-A")
                git("commit", "-q", "--allow-empty", "-m", "policy")
                env[name] = git("rev-parse", "HEAD")
            script = WORKFLOW["jobs"]["policy-history"]["steps"][-1]["run"]
            run = subprocess.run(["bash", "-e", "-c", script], check=False, cwd=repo, env=env, capture_output=True)
            return run.returncode, summary.read_text(encoding="utf-8") if summary.exists() else ""

    def test_exit_codes_and_summaries(self):
        history, mixed = RUNS / "history.json", RUNS / "mixed-up.json"
        for name, base, proposed, code, text in (
            ("weaker", {"k6.json": MAIN, "history.json": history}, {"k6.json": PR}, 1, "### Policy replay: REVIEW\n"),
            ("stricter", {"k6.json": MAIN, "history.json": history}, {"k6.json": KEEP}, 0, "no relaxation found\n"),
            ("invalid run", {"k6.json": MAIN, "history.json": mixed}, {"k6.json": PR}, 2, "| `2026-12-22` | invalid |"),
            ("invalid policy", {"k6.json": MAIN, "history.json": history}, {"k6.json": history}, 2, "not possible."),
            # The pull request replaces the history too, which has no effect.
            (
                "its own history",
                {"k6.json": MAIN, "history.json": history},
                {"k6.json": PR, "history.json": mixed},
                1,
                "REVIEW",
            ),
        ):
            with self.subTest(name):
                status, summary = self.job(base, proposed)
                self.assertEqual(status, code)
                self.assertIn(text, summary)
        self.assertEqual(self.job({"k6.json": MAIN}, {"k6.json": PR, "history.json": history}), (2, ""))

    def test_the_workflow_can_only_read(self):
        self.assertEqual(WORKFLOW["permissions"], {"contents": "read", "actions": "read"})
        self.assertNotIn("permissions", WORKFLOW["jobs"]["policy-history"])


if __name__ == "__main__":
    unittest.main()
