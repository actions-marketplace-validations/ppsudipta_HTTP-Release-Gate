"""Signed manifests. A stand-in for `gh` returns the kind of output that gh 2.108.0 gave for a real attestation."""

import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from http_release_gate import provenance as P
from http_release_gate import review as R

D = ROOT / "examples/policy-review"
HOME = "https://github.com/example/shop"
REVISION, OTHER = "a" * 40, "b" * 40
PRODUCER = """version: 1
repository: example/shop
repository-id: 1001
workflow: .github/workflows/load-test.yml
ref: refs/heads/main
"""
GH = """#!{python}
import json, os, sys, time
with open({log!r}, "w") as f:
    json.dump({{"argv": sys.argv[1:], "env": dict(os.environ), "manifest": open(sys.argv[3]).read()}}, f)
time.sleep({sleep})
sys.stderr.write("HIDDEN")
sys.stdout.write({output!r} if {code} == 0 else "HIDDEN")
sys.exit({code})
"""


def certificate(**fields):
    signer = f"{HOME}/.github/workflows/load-test.yml@refs/heads/main"
    return {
        "certificateIssuer": "CN=sigstore-intermediate,O=sigstore.dev",
        "subjectAlternativeName": signer,
        "issuer": "https://token.actions.githubusercontent.com",
        "buildSignerURI": signer,
        "runnerEnvironment": "github-hosted",
        "sourceRepositoryURI": HOME,
        "sourceRepositoryDigest": REVISION,
        "sourceRepositoryRef": "refs/heads/main",
        "sourceRepositoryIdentifier": "1001",
        "runInvocationURI": f"{HOME}/actions/runs/4711/attempts/2",
    } | fields


def answer(*certificates):
    return json.dumps([{"verificationResult": {"signature": {"certificate": c}}} for c in certificates])


@unittest.skipIf(os.name == "nt", "the stand-in for gh is a script")
class ProvenanceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name)
        self.log = self.tmp / "log.json"
        (self.tmp / "bin").mkdir()
        self.evidence = self.tmp / "evidence.ndjson"
        self.evidence.write_bytes((D / "checkout.ndjson").read_bytes())
        self.manifest = self.tmp / "manifest.json"
        self.write_manifest()
        for name, text in {"a.jsonl": "{}", "root.jsonl": "{}", "producer.yml": PRODUCER}.items():
            (self.tmp / name).write_text(text)
        self.stand_in(answer(certificate()))
        env = {"PATH": str(self.tmp / "bin"), "GH_TOKEN": "HIDDEN", "GITHUB_TOKEN": "HIDDEN", "GH_HOST": "HIDDEN"}
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)

    def write_manifest(self, **fields):
        digest = hashlib.sha256((D / "checkout.ndjson").read_bytes()).hexdigest()
        m = {"version": 1, "check": "checkout-smoke", "count": 20, "sha256": digest}
        self.manifest.write_text(json.dumps(m | fields))

    def stand_in(self, output="", code=0, sleep=0):
        gh = self.tmp / "bin/gh"
        gh.write_text(GH.format(python=sys.executable, log=str(self.log), output=output, code=code, sleep=sleep))
        gh.chmod(0o755)

    def both(self, *extra, signed=True, mode="--json", policy="main.json"):
        """Exit code, output and errors of `evaluate` and `review k6`."""
        options = ["--count", "20", "--evidence", self.evidence, "--manifest", self.manifest, "--check"]
        options += ["checkout-smoke", mode] if mode else ["checkout-smoke"]
        if signed:
            options += ["--attestation", self.tmp / "a.jsonl", "--trusted-root", self.tmp / "root.jsonl"]
            options += ["--producer", self.tmp / "producer.yml"]
        base = str(D / policy)
        for command, policies in ((R.evaluate, [base]), (R.main, ["k6", base, base])):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                try:
                    code = command([*policies, *map(str, options), *map(str, extra)])
                except SystemExit as exc:
                    code = exc.code
            yield code, out.getvalue(), err.getvalue()

    def refused(self, text, *extra, **options):
        """No rule is applied, and nothing from a file, from gh or from the environment is repeated."""
        with mock.patch.object(R, "observations", side_effect=AssertionError):
            for code, out, err in self.both(*extra, **options):
                self.assertEqual((code, out), (2, ""))
                self.assertIn(text, err)
                self.assertNotIn("HIDDEN", err)

    def test_signed_manifest(self):
        expected = {
            "status": "VERIFIED",
            "repository": "example/shop",
            "workflow": ".github/workflows/load-test.yml",
            "ref": "refs/heads/main",
            "repository_id": 1001,
            "run": "4711",
            "revision": REVISION,
            "not_checked": ["run", "revision"],
        }
        codes = [code for code, _, _ in self.both(signed=False)]
        for i, (code, out, _) in enumerate(self.both()):
            self.assertEqual((code, json.loads(out)["provenance"]), (codes[i], expected))
        both = ("--producer-run", "4711", "--producer-revision", REVISION)
        for _, out, _ in self.both(*both):
            self.assertEqual(json.loads(out)["provenance"], expected | {"not_checked": []})
        for _, out, _ in self.both("--producer-run", "4711", mode=None):
            self.assertIn("run 4711, commit " + REVISION + " (the commit not checked)", out)

    def test_policy_still_decides(self):
        self.stand_in(answer(certificate()))
        strict = self.tmp / "strict.json"
        for limit, status in (("p(95)<=1", 1), ("p(95)<=3600000", 0)):
            strict.write_text(json.dumps({"thresholds": {"http_req_duration": [limit]}}))
            code, out, _ = next(iter(self.both(policy=strict)))
            self.assertEqual((code, json.loads(out)["provenance"]["status"]), (status, "VERIFIED"))

    def test_what_gh_gets(self):
        list(self.both())
        seen = json.loads(self.log.read_text())
        self.assertEqual(seen["manifest"], self.manifest.read_text())
        self.assertNotIn("HIDDEN", json.dumps(seen["env"]))
        argv = seen["argv"]
        self.assertEqual(argv[:2], ["attestation", "verify"])
        self.assertNotIn(str(self.tmp / "a.jsonl"), argv)
        for option, value in {
            "--repo": "example/shop",
            "--signer-workflow": "example/shop/.github/workflows/load-test.yml",
            "--source-ref": "refs/heads/main",
            "--format": "json",
        }.items():
            self.assertEqual(argv[argv.index(option) + 1], value)
        self.assertIn("--deny-self-hosted-runners", argv)
        self.assertTrue({"--bundle", "--custom-trusted-root"} < set(argv))

    def test_another_signer(self):
        cases = [
            {"sourceRepositoryURI": "https://github.com/example/other"},
            {"sourceRepositoryIdentifier": "1002"},  # the same name, taken by somebody else
            {"sourceRepositoryRef": "refs/heads/feature"},
            {"buildSignerURI": f"{HOME}/.github/workflows/load-test.yml.yml@refs/heads/main"},
            {"buildSignerURI": f"{HOME}/.github/workflows/load-test.yml@refs/heads/feature"},
            {"issuer": "https://example.com"},
            {"runnerEnvironment": "self-hosted"},
            {"runInvocationURI": "https://github.com/example/other/actions/runs/4711/attempts/1"},
            {"runInvocationURI": None},
            {"sourceRepositoryDigest": "HIDDEN"},
        ]
        for case in cases:
            with self.subTest(case=case):
                self.stand_in(answer(certificate(**case)))
                self.refused("signed by another repository, workflow, ref, run or commit")
        for name in certificate():
            if name not in ("certificateIssuer", "subjectAlternativeName"):
                with self.subTest(missing=name):
                    self.stand_in(answer({k: v for k, v in certificate().items() if k != name}))
                    self.refused("signed by another")

    def test_run_and_commit(self):
        self.refused("signed by another", "--producer-run", "471")
        self.refused("signed by another", "--producer-revision", OTHER)
        # Each of the two has one of the values that are asked for.
        run = certificate(sourceRepositoryDigest=OTHER)
        commit = certificate(runInvocationURI=f"{HOME}/actions/runs/9/attempts/1")
        options = ("--producer-run", "4711", "--producer-revision", REVISION)
        self.stand_in(answer(run, commit))
        self.refused("signed by another", *options)
        self.stand_in(answer(run, commit, certificate()))
        self.assertEqual([code for code, _, _ in self.both(*options)][1], 0)

    def test_gh_refuses_or_is_unusable(self):
        self.stand_in(code=1)
        self.refused("gh did not accept the signature")
        for output in ("", "HIDDEN", "{}", "[1]", "null", '[{"verificationResult": {}}]', '[{"a": 1, "a": 1}]'):
            with self.subTest(output=output):
                self.stand_in(output)
                self.refused("gh gave an unknown answer")
        self.stand_in("[]")
        self.refused("signed by another")
        with mock.patch.object(P, "MAX_OUTPUT", 100):
            self.stand_in(answer(certificate()))
            self.refused("gh gave an unknown answer")
        with mock.patch.object(P, "SECONDS", 0.2):
            self.stand_in(answer(certificate()), sleep=5)
            self.refused("gh did not accept the signature")
        (self.tmp / "bin/gh").unlink()
        self.refused("gh) that verifies the signature was not found")

    def test_signed_manifest_of_other_evidence(self):
        self.evidence.write_bytes(self.evidence.read_bytes() + b" ")
        for code, out, err in self.both():
            self.assertEqual((code, out), (2, ""))
            self.assertIn("does not match the manifest", err)
        self.write_manifest(check="another")
        self.refused("does not match the manifest")

    def test_files_that_are_missing_empty_or_too_large(self):
        for name, limit in (("a.jsonl", P.MAX_ATTESTATION), ("root.jsonl", P.MAX_ROOT), ("producer.yml", 4096)):
            file = self.tmp / name
            good = file.read_text()
            for text in ("", good + " " * limit, None):
                with self.subTest(name=name, text=None if text is None else len(text)):
                    if text is None:
                        file.unlink()
                    else:
                        file.write_text(text)
                    self.refused("invalid")
            file.write_text(good)
        self.assertFalse(self.log.exists())

    def test_invalid_producers(self):
        for old, new in (
            ("version: 1", "version: 2"),
            ("version: 1", "version: true"),
            ("1001", "'1001'"),
            ("1001", "0"),
            ("example/shop", "HIDDEN"),
            ("example/shop", "--hostname/HIDDEN x"),
            (".github/workflows/load-test.yml", ".github/workflows/../HIDDEN.yml"),
            ("refs/heads/main", "main"),
            ("ref: refs/heads/main\n", ""),
            ("version: 1", "version: 1\nurl: HIDDEN"),
            ("version: 1", "version: 1\nversion: 1"),
        ):
            with self.subTest(new=new):
                (self.tmp / "producer.yml").write_text(PRODUCER.replace(old, new))
                self.refused("invalid")
        self.assertFalse(self.log.exists())

    def test_options_belong_together(self):
        signed = ["--attestation", self.tmp / "a.jsonl", "--trusted-root", self.tmp / "root.jsonl"]
        for options in (signed, signed[:2], signed[2:], ["--producer-run", "4711"], ["--producer-revision", REVISION]):
            with self.subTest(options=options):
                self.refused("invalid", *options, signed=False)
        for options in (("--producer-run", "4711/attempts/1"), ("--producer-revision", REVISION[:7])):
            with self.subTest(options=options):
                self.refused("invalid", *options)
        self.assertFalse(self.log.exists())
        for mode in ("demo", "gate", "history", "mutations", "coverage", "environments"):
            with self.subTest(mode=mode), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as e:
                R.main([mode, "--producer", "producer.yml"])
            self.assertEqual(e.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
