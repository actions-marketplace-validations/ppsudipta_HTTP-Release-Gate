"""Run the scripts of the CI examples against a loopback server."""

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from xml.etree import ElementTree as ET

import yaml

ROOT = Path(__file__).resolve().parents[1]
GITLAB = yaml.safe_load((ROOT / "examples/gitlab-ci.yml").read_text(encoding="utf-8"))["release-check"]
JENKINS = (ROOT / "examples/Jenkinsfile").read_text(encoding="utf-8")


class Products(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b'{"products": []}' if self.path == "/health" or self.server.healthy else b"{}"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@unittest.skipIf(os.name == "nt", "the examples run on a Unix runner")
class CIExamples(unittest.TestCase):
    def run_script(self, script, healthy, **variables):
        """The exit code and the folder that the script ran in."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        folder = Path(temp.name)
        (folder / "release-check.pyz").write_text("from http_release_gate.cli import main\nraise SystemExit(main())\n")
        server = ThreadingHTTPServer(("127.0.0.1", 0), Products)
        server.healthy = healthy
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.assertIn("--port 8001 ", script)
        script = script.replace("--port 8001 ", f"--port {server.server_port} ")
        script = script.replace("python3 ", f'"{sys.executable}" ')
        env = {"PATH": os.environ["PATH"], "PYTHONPATH": str(ROOT), **variables}
        run = subprocess.run(["sh", "-c", script], check=False, cwd=folder, env=env, capture_output=True, timeout=60)
        return run.returncode, folder

    def check_reports(self, script, name, **variables):
        for healthy, code, decision in ((True, 0, "pass"), (False, 1, "block")):
            with self.subTest(decision=decision):
                status, folder = self.run_script(script, healthy, **variables)
                self.assertEqual(status, code)
                files = sorted(path.name for path in folder.glob("gate-*"))
                self.assertEqual(files, [f"{name}.html", f"{name}.json", f"{name}.xml"])
                self.assertEqual(json.loads((folder / f"{name}.json").read_text())["decision"], decision)
                failures = ET.parse(folder / f"{name}.xml").getroot().findall("testcase/failure")
                self.assertEqual(len(failures), code)

    def test_gitlab(self):
        self.check_reports("\n".join(GITLAB["script"]), "gate-42", CI_JOB_ID="42")
        artifacts = GITLAB["artifacts"]
        self.assertEqual(artifacts["when"], "always")
        self.assertEqual(artifacts["paths"], ["gate-*.html", "gate-*.json"])
        self.assertEqual(artifacts["reports"], {"junit": "gate-*.xml"})

    def test_jenkins(self):
        script = JENKINS.split("sh '''")[1].split("'''")[0].replace("\\\\", "\\")
        self.check_reports(script, "gate-42", BUILD_NUMBER="42")
        always = JENKINS.split("always {")[1].split("}\n                }")[0]
        self.assertIn('archiveArtifacts artifacts: "gate-${env.BUILD_NUMBER}.*"', always)
        self.assertIn('junit testResults: "gate-${env.BUILD_NUMBER}.xml", allowEmptyResults: true', always)


if __name__ == "__main__":
    unittest.main()
