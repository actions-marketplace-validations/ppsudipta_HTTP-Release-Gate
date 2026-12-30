"""Opt-in time of each phase of an attempt (#57)."""
import io
import json
import shutil
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from http_release_gate.cli import check, main
from http_release_gate.phases import PHASES, PhaseClock, phase_report
from http_release_gate.request import Request

DELAY_MS = 300
MS = 1_000_000


class FakeClock:
    def __init__(self):
        self.now = 0

    def __call__(self):
        return self.now


class Script(io.RawIOBase):
    """Each read takes the time in front of its bytes."""

    def __init__(self, clock, steps):
        self.clock, self.steps = clock, list(steps)

    def readable(self):
        return True

    def readinto(self, buffer):
        if not self.steps:
            return 0
        wait, data = self.steps.pop(0)
        self.clock.now += wait * MS
        buffer[:len(data)] = data
        return len(data)


class FakeSocket:
    """Opening takes 2 ms, the handshake 5, each write 3."""

    def __init__(self, clock, steps):
        self.clock, self.steps = clock, steps

    def open(self, *_):
        self.clock.now += 2 * MS
        return self

    def wrap_socket(self, sock, **_):
        self.clock.now += 5 * MS
        return sock

    def sendall(self, _):
        self.clock.now += 3 * MS

    def makefile(self, _):
        return io.BufferedReader(Script(self.clock, self.steps))

    def settimeout(self, *_):
        pass

    setsockopt = close = settimeout


class Service(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        body = b'{"products": []}'
        if self.path == "/slow-headers":
            time.sleep(DELAY_MS / 1000)
        self.send_response(503 if self.path == "/down" else 200)
        self.send_header("Content-Length", str(len(body) + 9 * (self.path == "/cut")))
        self.end_headers()
        self.wfile.flush()
        if self.path == "/slow-body":
            time.sleep(DELAY_MS / 1000)
        if self.command == "GET":
            self.wfile.write(body)
        if self.path == "/cut":
            self.close_connection = True

    do_HEAD = do_GET

    def log_message(self, *args):
        pass


class PhaseTimings(unittest.TestCase):
    def serve(self, tls=None):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Service)
        if tls:
            server.socket = tls.wrap_socket(server.socket, server_side=True)
        worker = threading.Thread(target=server.serve_forever, args=(0.03,))
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(worker.join)
        self.addCleanup(server.shutdown)
        return server.server_port

    def run_cli(self, port, *args):
        output, errors = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            try:
                status = main(["--port", str(port), *args])
            except SystemExit as exc:
                status = exc.code
        return status, output.getvalue(), errors.getvalue()

    def report(self, port, route, *args, status=0):
        actual, output, errors = self.run_cli(port, "--route", route, "--samples", "2", "--phase-timings", *args)
        self.assertEqual(actual, status, errors)
        return json.loads(output)

    def observed(self, report):
        for phase in report["phases"].values():
            self.assertEqual(len(phase["values_ms"]), report["samples"])
        for attempt, total in enumerate(report["durations_ms"]):
            parts = [phase["values_ms"][attempt] or 0 for phase in report["phases"].values()]
            self.assertLessEqual(sum(parts), total)
        return {name: phase["observed"] for name, phase in report["phases"].items() if phase["observed"]}

    def exchange(self, steps, tls=False, **options):
        clock = FakeClock()
        sock = FakeSocket(clock, steps)
        with (patch("http_release_gate.phases.time.perf_counter_ns", clock),
              patch("socket.create_connection", sock.open)):
            report = check(1, None, "/", 1, 100, "a", request=Request(
                phase_timings=True, tls=sock if tls else None, **options))
        return report, {name: phase["values_ms"][0] for name, phase in report["phases"].items()}

    def test_exact_boundaries(self):
        head = b"HTTP/1.1 200 OK\r\nContent-Length: 8\r\n"
        steps = [(11, head[:1]), (13, head[1:]), (17, b"\r\n"), (19, b'{"a"'), (23, b": 1}")]
        report, phases = self.exchange(steps, tls=True)
        self.assertEqual(report["outcomes"], {"ok": 1})
        self.assertEqual(phases, {"connect": 2, "tls": 5, "send": 3, "first_byte": 11, "headers": 30,
                                  "body": 42, "validate": 0})
        self.assertEqual(sum(phases.values()), report["durations_ms"][0])

    def test_the_first_byte_can_bring_everything(self):
        _, phases = self.exchange([(11, b'HTTP/1.1 200 OK\r\nContent-Length: 8\r\n\r\n{"a": 1}')])
        self.assertEqual(phases, {"connect": 2, "tls": None, "send": 3, "first_byte": 11, "headers": 0,
                                  "body": 0, "validate": 0})

    def test_a_phase_that_did_not_complete_is_null(self):
        start = {"connect": 2, "tls": None, "send": 3}
        none = dict.fromkeys(PHASES)
        for outcome, steps, expected in [
            ("transport_error", [], start),
            ("transport_error", [(7, b"HTTP/1.1 ")], dict(start, first_byte=7)),
            ("http_503", [(7, b"HTTP/1.1 503 Down\r\n\r\n{}")], dict(start, first_byte=7, headers=0)),
            ("truncated_body", [(7, b"HTTP/1.1 200 OK\r\nContent-Length: 9\r\n\r\n{}")],
             dict(start, first_byte=7, headers=0)),
            ("invalid_json", [(7, b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n"), (4, b"no")],
             dict(start, first_byte=7, headers=0, body=4, validate=0)),
        ]:
            with self.subTest(outcome=outcome, steps=steps):
                report, phases = self.exchange(steps)
                self.assertEqual(report["outcomes"], {outcome: 1})
                self.assertEqual(phases, {**none, **expected})

    def test_validation_has_its_own_time(self):
        clock = FakeClock()

        def slow_parse(*_, **__):
            clock.now += 29 * MS
            return {"a": 1}

        sock = FakeSocket(clock, [(1, b'HTTP/1.1 200 OK\r\nContent-Length: 8\r\n\r\n{"a": 1}')])
        with (patch("http_release_gate.phases.time.perf_counter_ns", clock),
              patch("socket.create_connection", sock.open), patch("http_release_gate.cli.json.loads", slow_parse)):
            report = check(1, None, "/", 1, 100, "a", request=Request(phase_timings=True))
        self.assertEqual(report["phases"]["validate"]["values_ms"], [29])
        self.assertEqual(report["phases"]["body"]["values_ms"], [0])

    def test_nearest_rank_counts_only_completed_phases(self):
        clocks = []
        for value in [None, *range(20, 0, -1)]:
            clock = PhaseClock()
            clock.ended_ns = {} if value is None else {"body": value * MS}
            clocks.append(clock)
        body = phase_report(clocks)["body"]
        self.assertEqual((body["observed"], body["p50_ms"], body["p95_ms"]), (20, 10, 19))
        self.assertEqual(body["values_ms"][:2], [None, 20])
        self.assertEqual(phase_report(clocks)["tls"],
                         {"observed": 0, "p50_ms": None, "p95_ms": None, "values_ms": [None] * 21})

    def test_delays_show_in_their_own_phase(self):
        port = self.serve()
        for route, slow in (("/slow-headers", "first_byte"), ("/slow-body", "body")):
            for extra in ((), ("--concurrency", "2"), ("--deadline-ms", "20000")):
                with self.subTest(route=route, extra=extra):
                    report = self.report(port, route, "--require-key", "products", *extra)
                    self.assertEqual(set(self.observed(report).items()),
                                     {(name, 2) for name in PHASES if name != "tls"})
                    p50 = {name: phase["p50_ms"] or 0 for name, phase in report["phases"].items()}
                    self.assertGreater(p50[slow], DELAY_MS / 2)  # a loaded runner may read the clock late
                    self.assertEqual(max(p50, key=p50.get), slow)

    def test_failures_over_loopback(self):
        port = self.serve()
        sent = ["connect", "send", "first_byte", "headers"]
        for route, expected in (("/down", sent), ("/cut", sent)):
            with self.subTest(route=route):
                self.assertEqual(self.observed(self.report(port, route, status=1)), dict.fromkeys(expected, 2))
        with ThreadingHTTPServer(("127.0.0.1", 0), Service) as closed:
            unused = closed.server_port
        report = self.report(unused, "/", status=1)
        self.assertEqual((report["outcomes"], self.observed(report)), ({"transport_error": 2}, {}))

    def test_a_reused_connection_has_one_connect(self):
        port = self.serve()
        for extra in ((), ("--method", "HEAD")):
            with self.subTest(extra=extra):
                report = self.report(port, "/", "--keep-alive", *extra)
                self.assertEqual(self.observed(report),
                                 {"connect": 1, "send": 2, "first_byte": 2, "headers": 2, "body": 2})
                self.assertIsNone(report["phases"]["connect"]["values_ms"][1])

    @unittest.skipUnless(shutil.which("openssl"), "OpenSSL is needed to make a certificate")
    def test_the_handshake_is_apart_from_the_connection(self):
        with tempfile.TemporaryDirectory() as folder:
            cert, key = Path(folder, "cert.pem"), Path(folder, "key.pem")
            subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                            "-nodes", "-days", "1", "-subj", "/CN=127.0.0.1", "-addext",
                            "subjectAltName=IP:127.0.0.1", "-keyout", str(key), "-out", str(cert)],
                           check=True, capture_output=True)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.load_cert_chain(cert, key)
            report = self.report(self.serve(context), "/", "--https", "--ca-file", str(cert))
        self.assertEqual(self.observed(report), dict.fromkeys([name for name in PHASES if name != "validate"], 2))

    def test_text_has_a_line_for_each_observed_phase(self):
        port, other = self.serve(), self.serve()
        args = ("--route", "/", "--samples", "2", "--format", "text")
        _, plain, _ = self.run_cli(port, *args)
        _, output, _ = self.run_cli(port, *args, "--phase-timings")
        self.assertNotIn("Phases", plain)
        self.assertRegex(output, r"Phases      p95 of each phase by itself, they do not add up to the p95 above\n"
                                 r"  connect    [\d.]+ ms \(2/2\)\n  send ")
        self.assertNotIn("tls", output)
        _, output, _ = self.run_cli(port, *args, "--phase-timings", "--baseline-port", str(other))
        self.assertRegex(output, r"  body       [\d.]+ ms \(2/2\), baseline [\d.]+ ms \(2/2\)\n")

    def test_other_output_and_a_run_without_the_option_stay_the_same(self):
        port = self.serve()
        self.assertNotIn("phases", self.run_cli(port, "--route", "/", "--samples", "1")[1])
        for form in ("json-v1", "markdown", "prometheus"):
            with self.subTest(form=form):
                status, output, _ = self.run_cli(port, "--route", "/", "--samples", "1", "--phase-timings",
                                                 "--format", form)
                self.assertEqual(status, 0)
                self.assertNotIn("phase", output.lower())
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
            main(["--config", "missing.yml", "--phase-timings"])
        self.assertEqual(caught.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
