"""Opt-in warm-up requests before the measured samples (#55)."""
import json
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from http_release_gate.cli import main

COLD_MS = 300


class ColdStart(BaseHTTPRequestHandler):
    """The first ``server.cold`` work requests are slow, the one numbered ``server.broken`` fails."""

    def do_GET(self):
        self.server.paths.append(self.path)
        status = 200
        if self.path == "/work":
            seen = self.server.paths.count("/work")
            if seen <= self.server.cold:
                time.sleep(COLD_MS / 1000)
            if seen == self.server.broken:
                status = 503
        elif self.path == "/down":
            status = 500
        self.send_response(status)
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *args):
        pass


class WarmUp(unittest.TestCase):
    def setUp(self):
        self.server = HTTPServer(("127.0.0.1", 0), ColdStart)
        self.server.paths, self.server.cold, self.server.broken = [], 0, 0
        worker = threading.Thread(target=self.server.serve_forever, args=(0.03,))
        worker.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(worker.join)
        self.addCleanup(self.server.shutdown)

    def run_cli(self, *args, port=None):
        output, errors = StringIO(), StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            try:
                status = main(["--port", str(port or self.server.server_port), *args])
            except SystemExit as exc:
                status = exc.code
        return status, output.getvalue(), errors.getvalue()

    def report(self, status, *args, **options):
        actual, output, errors = self.run_cli(*args, **options)
        self.assertEqual(actual, status, errors)
        return json.loads(output)

    def test_slow_warm_ups_cannot_change_the_measured_statistics(self):
        for extra in ((), ("--concurrency", "2"), ("--keep-alive",)):
            with self.subTest(extra=extra):
                self.server.paths.clear()
                self.server.cold = 2
                report = self.report(0, "--route", "/work", "--warm-up", "2", "--samples", "5",
                                     "--max-p95-ms", str(COLD_MS), "--max-p99-ms", str(COLD_MS), *extra)
                warm = report["warm_up"]
                self.assertEqual((warm["requested"], warm["completed"], warm["outcomes"]), (2, 2, {"ok": 2}))
                self.assertGreaterEqual(min(warm["durations_ms"]), COLD_MS)
                self.assertEqual((report["samples"], report["outcomes"]), (5, {"ok": 5}))
                self.assertEqual(len(report["durations_ms"]), 5)
                self.assertEqual(report["p95_ms"], max(report["durations_ms"]))
                self.assertNotIn("reason", report)
                self.assertEqual(self.server.paths, ["/work"] * 7)

    def test_a_failed_warm_up_blocks_and_skips_the_measured_work(self):
        self.server.broken = 2
        report = self.report(1, "--route", "/work", "--warm-up", "3", "--samples", "5", "--stop-when-impossible")
        self.assertEqual(self.server.paths, ["/work"] * 2, "nothing may follow the failed warm-up")
        self.assertEqual((report["decision"], report["reason"]), ("block", "warm_up_failed"))
        warm = report["warm_up"]
        self.assertEqual((warm["requested"], warm["completed"], warm["outcomes"]), (3, 2, {"ok": 1, "http_503": 1}))
        self.assertEqual((report["samples"], report["outcomes"], report["p95_ms"], report["success_pct"]),
                         (0, {}, None, None))
        self.assertIn("Warm-up request 2 of 3 failed (http_503)", report["explanation"])

    def test_a_warm_up_gets_the_assertions_of_a_sample(self):
        report = self.report(1, "--route", "/work", "--warm-up", "1", "--require-key", "products")
        self.assertEqual(report["warm_up"]["outcomes"], {"missing_key": 1})
        self.assertEqual(self.server.paths, ["/work"])

    def test_readiness_comes_first(self):
        report = self.report(0, "--ready", "/ready", "--work", "/work", "--warm-up", "1", "--samples", "2")
        self.assertEqual(self.server.paths, ["/ready", "/work", "/work", "/work"])
        self.assertEqual((report["ready"], report["warm_up"]["completed"], report["samples"]), ("ok", 1, 2))
        self.server.paths.clear()
        report = self.report(1, "--ready", "/down", "--work", "/work", "--warm-up", "1", "--samples", "2")
        self.assertEqual(self.server.paths, ["/down"])
        self.assertEqual((report["warm_up"]["completed"], report["samples"]), (0, 0))
        self.assertIn("Readiness failed", report["explanation"])

    def test_default_reports_are_unchanged(self):
        for extra in ((), ("--warm-up", "0")):
            for form in ("json", "json-v1", "text", "markdown"):
                with self.subTest(extra=extra, form=form):
                    self.server.paths.clear()
                    status, output, _ = self.run_cli("--route", "/work", "--samples", "2", "--format", form, *extra)
                    self.assertEqual((status, self.server.paths), (0, ["/work"] * 2))
                    self.assertNotIn("warm", output.lower())

    def test_every_readable_report_shows_the_warm_up_apart(self):
        for form in ("text", "markdown"):
            for broken, line in ((0, "2/2 successful"), (3, "2/2 successful"), (1, "0/2 successful")):
                with self.subTest(form=form, broken=broken):
                    self.server.paths.clear()
                    self.server.broken = broken
                    _, output, _ = self.run_cli("--route", "/work", "--warm-up", "2", "--samples", "3",
                                                "--format", form)
                    self.assertIn(line, output)
                    self.assertIn("not in the statistics", output)

    def test_files_show_the_warm_up_and_only_equal_ones_compare(self):
        with TemporaryDirectory() as folder:
            files = []
            for name, extra in (("cold", ()), ("warm", ("--warm-up", "2")), ("again", ("--warm-up", "2"))):
                page, saved = f"{folder}/{name}.html", f"{folder}/{name}.json"
                self.assertEqual(self.run_cli("--route", "/work", "--samples", "3", "--html", page,
                                              "--json-report", saved, *extra)[0], 0)
                self.assertEqual("Warm-up <b>2/2 successful" in Path(page).read_text("utf-8"), bool(extra))
                self.assertEqual(json.loads(Path(saved).read_text("utf-8"))["settings"].get("warm_up"),
                                 2 if extra else None)
                files.append(saved)
            cold, warm, again = files
            with redirect_stdout(StringIO()), redirect_stderr(StringIO()) as errors:
                self.assertEqual(main(["compare", warm, again]), 0)
                with self.assertRaises(SystemExit) as caught:
                    main(["compare", cold, warm])
            self.assertEqual(caught.exception.code, 2)
            self.assertIn("request settings must match", errors.getvalue())

    def test_an_absent_service_names_its_port(self):
        with HTTPServer(("127.0.0.1", 0), ColdStart) as closed:
            port = closed.server_port
        report = self.report(1, "--route", "/work", "--warm-up", "2", port=port)
        self.assertIn(f"Could not connect to port {port}", report["explanation"])
        self.assertEqual(report["warm_up"]["completed"], 1)

    def test_unsupported_input_is_refused_before_traffic(self):
        for args in (
            ("--route", "/work", "--warm-up", "-1"),
            ("--route", "/work", "--warm-up", "21"),
            ("--route", "/work", "--warm-up", "1", "--method", "HEAD"),
            ("--route", "/work", "--warm-up", "1", "--baseline-port", "9"),
        ):
            with self.subTest(args=args):
                status, output, errors = self.run_cli(*args)
                self.assertEqual((status, output, self.server.paths), (2, "", []))
                self.assertIn("warm-up", errors)


if __name__ == "__main__":
    unittest.main()
