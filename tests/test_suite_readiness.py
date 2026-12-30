"""A YAML suite waits for the service once, before the first measured request."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import StringIO
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET

from jsonschema import Draft202012Validator

from http_release_gate.cli import main
from http_release_gate.review import native_suite

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / "docs/report-v1.schema.json").read_text(encoding="utf-8"))
SECTION = "readiness: {route: /private-ready, retries: 4, delay-ms: 50}\n"
ENDPOINTS = "endpoints:\n  - {route: /private-a, samples: 2, name: first}\n  - {route: /private-b, samples: 1}\n"
FAILED = "Readiness failed after 5 attempts (http_503). No endpoint was measured."


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.seen.append(self.path)
        self.server.credentials |= "Authorization" in self.headers
        starting = self.path == "/private-ready" and len(self.server.seen) < self.server.ready_at
        self.send_response(503 if starting else 200)
        self.end_headers()

    def log_message(self, *args):
        pass


class SuiteReadinessTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.config = self.folder / "gate.yml"
        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        worker = threading.Thread(target=self.server.serve_forever, args=(0.05,))
        worker.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(worker.join)
        self.addCleanup(self.server.shutdown)

    def start(self, ready_at, section=SECTION):
        """A service whose readiness succeeds from this request on."""
        self.server.seen, self.server.credentials, self.server.ready_at = [], False, ready_at
        self.config.write_text(f"port: {self.server.server_port}\n{section}{ENDPOINTS}", encoding="utf-8")

    def gate(self, *args):
        output, errors = StringIO(), StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            try:
                code = main(["--config", str(self.config), *args])
            except SystemExit as exc:
                code = exc.code
        self.assertNotIn("private", output.getvalue() + errors.getvalue())
        return code, output.getvalue()

    def test_the_third_attempt_succeeds_and_only_then_the_endpoints_are_measured(self):
        self.start(3)
        code, output = self.gate("--format", "json", "--junit", str(self.folder / "gate.xml"))
        self.assertEqual(code, 0, output)
        self.assertEqual(self.server.seen, ["/private-ready"] * 3 + ["/private-a"] * 2 + ["/private-b"])
        self.assertFalse(self.server.credentials)
        suite = json.loads(output)
        self.assertEqual(suite["readiness"], {"outcome": "ok", "attempts": 3, "explanation": "Readiness ok after 3 attempts."})
        self.assertEqual([(row["samples"], len(row["durations_ms"])) for row in suite["endpoints"]], [(2, 2), (1, 1)])
        root = ET.parse(self.folder / "gate.xml").getroot()
        self.assertEqual([root.get(key) for key in ("tests", "failures", "skipped")], ["3", "0", "0"])
        self.assertEqual([case.get("name") for case in root], ["readiness", "first", "endpoint-2"])
        self.assertIsNone(root[0].get("time"))

    def test_a_service_that_never_starts_gets_no_measured_request(self):
        for args, status in (((), 1), (("--report-only",), 0)):
            self.start(99)
            xml, page = self.folder / f"{status}.xml", self.folder / f"{status}.html"
            code, output = self.gate("--format", "json-v1", "--junit", str(xml), "--html", str(page), *args)
            self.assertEqual(code, status, output)
            self.assertEqual(self.server.seen, ["/private-ready"] * 5)
            report = json.loads(output)
            Draft202012Validator(SCHEMA).validate(report)
            self.assertEqual((report["decision"], report["readiness"]), ("block", {"outcome": "http_503", "attempts": 5}))
            for row in report["checks"]:
                self.assertEqual((row["samples"], row["success_pct"], row["p95_ms"]), (0, None, None))
            root = ET.parse(xml).getroot()
            self.assertEqual([root.get(key) for key in ("tests", "failures", "skipped")], ["3", "1", "2"])
            self.assertEqual(root.find("testcase[@name='readiness']/failure").get("message"), FAILED)
            self.assertEqual([case.get("time") for case in root], [None] * 3)
            self.assertEqual(len(root.findall("testcase/skipped")), 2)
            self.assertIn(FAILED, page.read_text(encoding="utf-8"))

    def test_every_text_output_says_that_nothing_was_measured(self):
        for style in ("text", "markdown", "prometheus"):
            self.start(99)
            code, output = self.gate("--format", style)
            self.assertEqual(code, 1, output)
            if style == "prometheus":
                self.assertIn("\nrelease_check_ready 0\n", output)
                self.assertIn('release_check_endpoint_success_ratio{endpoint="1"} NaN', output)
                self.assertIn('release_check_endpoint_p95_seconds{endpoint="2"} NaN', output)
            else:
                self.assertIn(FAILED, output)

    def test_the_action_summary_shows_the_skipped_work(self):
        self.start(99)
        summary = self.folder / "summary.md"
        env = {**os.environ, "CHECK_CONFIG": str(self.config), "GITHUB_OUTPUT": str(self.folder / "output"),
               "GITHUB_STEP_SUMMARY": str(summary)}
        result = subprocess.run([sys.executable, str(ROOT / "tools/action_gate.py")], env=env, capture_output=True,
                                text=True, check=False)
        self.assertEqual(result.returncode, 1, result.stderr)
        text = summary.read_text(encoding="utf-8")
        self.assertIn(FAILED, text)
        self.assertEqual(text.count("| Skipped | Skipped |"), 2)

    def test_a_policy_without_the_section_is_unchanged(self):
        self.start(99, section="")
        code, output = self.gate("--format", "json")
        self.assertEqual((code, set(json.loads(output))), (0, {"decision", "endpoints"}))
        self.assertEqual(self.server.seen, ["/private-a"] * 2 + ["/private-b"])
        self.assertNotIn("release_check_ready", self.gate("--format", "prometheus")[1])

    def test_an_invalid_section_exits_2_before_any_request(self):
        for section in ("readiness: /private-ready\n", "readiness: {retries: 1}\n",
                        "readiness: {route: /private-ready, retries: 31}\n",
                        "readiness: {route: //private-ready}\n"):
            self.start(1, section)
            with self.subTest(section=section), patch("http_release_gate.cli.probe") as probe:
                self.assertEqual(self.gate()[0], 2)
                probe.assert_not_called()

    def test_review_refuses_two_policies_with_different_sections(self):
        self.start(1)
        other = self.folder / "other.yml"
        other.write_text(self.config.read_text(encoding="utf-8"), encoding="utf-8")
        self.assertEqual(len(native_suite(self.config, other)), 2)
        self.start(1, section="")
        with self.assertRaises(ValueError):
            native_suite(self.config, other)


if __name__ == "__main__":
    unittest.main()
