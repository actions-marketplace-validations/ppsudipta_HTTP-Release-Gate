"""A wall-clock bound for each attempt on a single GET route."""
import json
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import StringIO
from pathlib import Path

from http_release_gate.cli import main
from http_release_gate.deadline import DeadlineConnection, DeadlineExceeded

PAUSE = 0.05
MARGIN_MS = 3000  # Generous: a loaded runner may wake up late.


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        self.server.paths.append(self.path)
        if self.path == "/headers":
            self.trickle(b"HTTP/1.1 200 OK\r\nX-Slow: ", b"private")
        elif self.path == "/interim":
            self.trickle(b"", b"HTTP/1.1 100 Continue\r\n\r\n")
        elif self.path == "/chunks":
            self.trickle(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n", b"7\r\nprivate\r\n")
        elif self.path == "/length":
            self.trickle(b"HTTP/1.1 200 OK\r\nContent-Length: 60000\r\n\r\n", b"p")
        elif self.path == "/stalled":
            self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Length: 9\r\n\r\n")
            self.server.stopping.wait(10)
        else:
            self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Length: 10\r\n\r\n")
            for _ in range(10):
                if self.path == "/steady":
                    time.sleep(PAUSE)
                self.wfile.write(b"1")

    def trickle(self, start, piece):
        """Keep each socket operation fast and the response endless, until the client is gone."""
        try:
            self.wfile.write(start)
            while not self.server.stopping.wait(PAUSE):
                self.wfile.write(piece)
        except OSError:
            self.server.hangups.release()

    def handle(self):
        try:
            super().handle()
        except OSError:
            pass
        self.close_connection = True

    def log_message(self, *args):
        pass


class DeadlineTests(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.paths = []
        self.server.hangups = threading.Semaphore(0)
        self.server.stopping = threading.Event()
        worker = threading.Thread(target=self.server.serve_forever, args=(0.05,))
        worker.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(worker.join)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.server.stopping.set)

    def run_cli(self, *args, port=None):
        output, errors = StringIO(), StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            try:
                status = main(["--port", str(port or self.server.server_port), *args])
            except SystemExit as exc:
                status = exc.code
        return status, output.getvalue(), errors.getvalue()

    def check(self, outcomes, *args, **options):
        status, output, errors = self.run_cli(*args, **options)
        self.assertEqual(status, int(set(outcomes) != {"ok"}), errors)
        report = json.loads(output)
        self.assertEqual(report["outcomes"], outcomes)
        return report

    def assert_expired(self, report, deadline_ms):
        for duration in report["durations_ms"]:
            self.assertGreaterEqual(duration, deadline_ms)
            self.assertLess(duration, deadline_ms + MARGIN_MS)
        self.assertEqual(report["p95_ms"], max(report["durations_ms"]))

    def assert_hung_up(self, connections=1):
        for _ in range(connections):
            self.assertTrue(self.server.hangups.acquire(timeout=10), "a connection stayed open")

    def test_endless_responses_end_at_the_deadline(self):
        for route in ("/headers", "/interim", "/chunks", "/length"):
            with self.subTest(route=route):
                self.server.paths.clear()
                threads = threading.active_count()
                report = self.check({"deadline_exceeded": 1}, "--route", route, "--samples", "1",
                                    "--timeout-ms", "10000", "--deadline-ms", "400")
                self.assert_expired(report, 400)
                self.assert_hung_up()
                self.assertLessEqual(threading.active_count(), threads + 1)  # the fixture's own handler
                self.assertEqual(self.server.paths, [route], "an expired attempt was sent again")
                self.assertNotIn("private", json.dumps(report).lower())

    def test_a_slow_response_within_the_deadline_passes(self):
        for route in ("/fast", "/steady"):
            with self.subTest(route=route):
                report = self.check({"ok": 2}, "--route", route, "--samples", "2", "--timeout-ms", "10000",
                                    "--deadline-ms", "20000", "--min-pct", "100")
                self.assertEqual(report["deadline_ms"], 20000)
        report = self.check({"ok": 1}, "--route", "/steady", "--samples", "1")
        self.assertNotIn("deadline_ms", report)

    def test_the_socket_timeout_still_ends_a_silent_response(self):
        report = self.check({"transport_error": 1}, "--route", "/stalled", "--samples", "1",
                            "--timeout-ms", "200", "--deadline-ms", "10000")
        self.assertLess(report["p95_ms"], 200 + MARGIN_MS)
        report = self.check({"deadline_exceeded": 1}, "--route", "/stalled", "--samples", "1",
                            "--timeout-ms", "10000", "--deadline-ms", "200")
        self.assert_expired(report, 200)

    def test_every_attempt_has_a_deadline_of_its_own(self):
        for workers in ("1", "3"):
            with self.subTest(workers=workers):
                report = self.check({"deadline_exceeded": 3}, "--route", "/length", "--samples", "3",
                                    "--concurrency", workers, "--deadline-ms", "300")
                self.assert_expired(report, 300)
                self.assert_hung_up(3)

    def test_a_step_that_returns_too_late_has_expired(self):
        connection = DeadlineConnection(1, timeout=10, deadline=0.05)
        with self.assertRaises(DeadlineExceeded), connection._step():
            time.sleep(0.1)

    def test_a_silent_tls_handshake_ends_at_the_deadline(self):
        with socket.create_server(("127.0.0.1", 0)) as silent:
            report = self.check({"deadline_exceeded": 1}, "--https", "--route", "/fast", "--samples", "1",
                                "--timeout-ms", "10000", "--deadline-ms", "300", port=silent.getsockname()[1])
        self.assert_expired(report, 300)

    @unittest.skipUnless(shutil.which("openssl"), "needs openssl to generate an ephemeral certificate")
    def test_tls_is_still_verified(self):
        with tempfile.TemporaryDirectory() as folder:
            key, cert = Path(folder) / "key.pem", Path(folder) / "cert.pem"
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                            "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1",
                            "-keyout", key, "-out", cert], check=True, capture_output=True, timeout=30)
            tls = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
            tls.minimum_version = ssl.TLSVersion.TLSv1_2
            tls.load_cert_chain(cert, key)
            self.server.socket = tls.wrap_socket(self.server.socket, server_side=True)
            args = ("--https", "--samples", "1", "--timeout-ms", "10000", "--route")
            trusted = ("--ca-file", str(cert), "--deadline-ms")
            self.check({"ok": 1}, *args, "/fast", *trusted, "20000")
            self.assert_expired(
                self.check({"deadline_exceeded": 1}, *args, "/length", *trusted, "1000"), 1000)
            self.assert_hung_up()
            self.check({"transport_error": 1}, *args, "/fast", "--deadline-ms", "20000")

    def test_reports_name_the_deadline(self):
        args = ("--route", "/length", "--samples", "1", "--deadline-ms", "100", "--format")
        status, output, _ = self.run_cli(*args, "text")
        self.assertEqual(status, 1)
        self.assertIn("Deadline    100 ms for each attempt", output)
        self.assertIn("1/1 requests: Attempt exceeded its deadline.", output)
        _, output, _ = self.run_cli(*args, "json-v1")
        self.assertEqual(json.loads(output)["settings"]["deadline_ms"], 100)

    def test_saved_reports_with_different_deadlines_are_not_compared(self):
        with tempfile.TemporaryDirectory() as folder:
            files = {}
            for name, option in (("none", ()), ("short", ("--deadline-ms", "20000")),
                                 ("long", ("--deadline-ms", "30000")), ("bad", ("--deadline-ms", "20000"))):
                files[name] = str(Path(folder) / name)
                self.check({"ok": 1}, "--route", "/fast", "--samples", "1", "--json-report", files[name], *option)
            text = Path(files["bad"]).read_text().replace("20000", "0")
            Path(files["bad"]).write_text(text)
            for left, right, expected in (("none", "none", 0), ("short", "short", 0), ("none", "short", 2),
                                          ("short", "long", 2), ("bad", "bad", 2)):
                with self.subTest(left=left, right=right), redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                    try:
                        status = main(["compare", files[left], files[right]])
                    except SystemExit as exc:
                        status = exc.code
                    self.assertEqual(status, expected)

    def test_invalid_options_send_no_requests(self):
        for args in (
            ("--route", "/fast", "--deadline-ms", "0"),
            ("--route", "/fast", "--deadline-ms", "3600001"),
            ("--route", "/fast", "--deadline-ms", "100", "--keep-alive"),
            ("--route", "/fast", "--deadline-ms", "100", "--method", "HEAD"),
            ("--ready", "/ready", "--work", "/fast", "--deadline-ms", "100"),
        ):
            with self.subTest(args=args):
                status, _, errors = self.run_cli(*args)
                self.assertEqual(status, 2)
                self.assertIn("deadline-ms", errors)
        self.assertEqual(self.server.paths, [])


if __name__ == "__main__":
    unittest.main()
