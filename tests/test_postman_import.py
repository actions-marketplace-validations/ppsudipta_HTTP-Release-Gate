"""Import synthetic Postman collections and check what the policy keeps, skips and never shows."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from http_release_gate.cli import main
from http_release_gate.suite import load_policy

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = "https://schema.getpostman.com/json/collection/v2.1.0/collection.json"
FAKE = "made-up-sensitive-value"
BEARER = {"type": "bearer", "bearer": [{"key": "token", "value": FAKE}]}
SCRIPT = [{"listen": "prerequest", "script": {"exec": ["", f"pm.variables.set('x', '{FAKE}')"]}}]


def ask(path="/ok", **settings):
    return {"name": FAKE, "request": {"method": "GET", "url": "{{baseUrl}}" + path, **settings}}


def folder(*items, **settings):
    return {"name": FAKE, "item": list(items), **settings}


class PostmanImportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.config = Path(tmp.name) / "gate.yml"
        self.source = Path(tmp.name) / "collection.json"
        network = patch("socket.socket")
        self.addCleanup(network.stop)
        self.network = network.start()

    def run_main(self, *args, code=0):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                status = main([str(arg) for arg in args])
            except SystemExit as exc:
                status = exc.code
        self.assertEqual(status, code, out.getvalue())
        self.assertNotIn(FAKE, out.getvalue())
        self.network.assert_not_called()
        return out.getvalue()

    def load(self, content, *args, code=0):
        self.config.unlink(missing_ok=True)
        self.source.write_text(content if isinstance(content, str) else json.dumps(content))
        said = self.run_main("init", "--from-postman", self.source, "--output", self.config, *args, code=code)
        self.assertEqual(self.config.exists(), code == 0)
        if code:
            return said, []
        self.assertNotIn(FAKE, self.config.read_text())
        self.run_main("--validate-config", self.config)
        return said, [row.route for row in load_policy(self.config)[1]]

    def collection(self, *items, **settings):
        return {"info": {"name": FAKE, "schema": SCHEMA}, "item": list(items), **settings}

    def test_the_example_becomes_a_valid_policy(self):
        self.run_main("init", "--from-postman", ROOT / "examples/postman-collection.json",
                      "--port", 18887, "--output", self.config)
        self.run_main("--validate-config", self.config)
        port, rows = load_policy(self.config)
        self.assertEqual((port, [row.route for row in rows]), (18887, ["/work", "/version"]))
        self.assertEqual(rows[0].expected_statuses, (200,))

    def test_each_reason_skips_and_is_counted(self):
        parts = {"host": ["localhost"], "path": ["ok"]}
        reasons = {
            "method": [ask(method="POST"), ask(method="HEAD")],
            "authentication": [ask(auth=BEARER), ask(auth={}), ask(url=f"http://user:{FAKE}@localhost/ok")],
            "header": [ask(header=[{"key": "X-Api-Key", "value": FAKE}]),
                       ask(header=[{"key": "Accept", "value": "{{type}}"}])],
            "script": [dict(ask(), event=SCRIPT),
                       dict(ask(), event=[{"listen": "test", "script": {"src": "https://example.invalid/a.js"}}])],
            "body": [ask(body={"mode": "raw", "raw": FAKE}), ask(body={"raw": FAKE})],
            "query data": [ask(f"/ok?key={FAKE}"), ask(url=dict(parts, query=[{"key": "a", "value": FAKE}])),
                           ask(url=dict(parts, raw=f"localhost/ok?key={FAKE}"))],
            "variable or unsupported path": [
                ask("/users/{{id}}"), ask("/users/:id"), ask("/a/../b"), ask("//other"), ask("{{path}}"), ask("ok"),
                ask(url={"host": ["{{baseUrl}}{{path}}"], "path": []}),
                ask(url={"host": ["localhost"], "path": ["users", ":id"], "variable": [{"key": "id", "value": FAKE}]})],
            "incomplete request": [ask(url=None), ask(url={}), ask(header="X-Api-Key: " + FAKE)],
        }
        for reason, items in reasons.items():
            for item in items:
                with self.subTest(reason=reason, item=item):
                    said, routes = self.load(self.collection(ask("/kept"), item))
                    self.assertEqual(routes, ["/kept"])
                    self.assertIn(f"Skipped 1 requests ({reason}: 1).", said)
        said, _ = self.load(self.collection(*[item for items in reasons.values() for item in items]), code=2)
        self.assertIn("variable or unsupported path: 8, authentication: 3", said)

    def test_what_is_not_sent_does_not_skip(self):
        off = {"key": "X-Api-Key", "value": FAKE, "disabled": True}
        for item in [
            ask(header=[{"key": "accept", "value": "text/plain"}, off]),
            ask(url={"raw": "{{baseUrl}}/ok", "host": ["{{baseUrl}}"], "path": ["ok"], "query": [off]}),
            ask(body={"mode": "raw", "raw": "", "options": {"raw": {"language": "json"}}}),
            ask(body={"mode": "raw", "raw": FAKE, "disabled": True}),
            dict(ask(), event=[{"listen": "test", "script": {"exec": [""]}}, dict(SCRIPT[0], disabled=True)]),
            {"request": "http://example.invalid:9000/ok#part"},
            {"request": {"url": {"host": "example.invalid", "path": "/ok"}}},
        ]:
            with self.subTest(item=item):
                self.assertEqual(self.load(self.collection(item))[1], ["/ok"])

    def test_the_nearest_auth_counts_and_scripts_add_up(self):
        public = {"type": "noauth"}
        for expected, content in [
            (["/open"], self.collection(ask("/closed"), folder(folder(ask("/open")), auth=public), auth=BEARER)),
            (["/open"], self.collection(folder(ask("/closed"), ask("/open", auth=public), auth=BEARER))),
            (["/open"], self.collection(ask("/open"), folder(folder(ask("/closed"), auth=None), auth=BEARER))),
            (["/open"], self.collection(folder(folder(ask("/closed")), event=SCRIPT), ask("/open"))),
        ]:
            with self.subTest(content=content):
                self.assertEqual(self.load(content)[1], expected)
        self.load(self.collection(ask(), event=SCRIPT), code=2)

    def test_order_repeats_and_the_limit(self):
        routes = [f"/r{number}" for number in range(20)]
        items = [ask(route) for route in routes]
        self.assertEqual(self.load(self.collection(folder(*items[:9]), *items[9:], items[0]))[1], routes)
        said, _ = self.load(self.collection(*items, ask("/one-more")), code=2)
        self.assertIn("more than 20 eligible routes", said)

    def test_malformed_files_are_refused(self):
        good = self.collection(ask())
        for content in [
            "", "[]", "{", '{"info": 1, "info": 1}', "[" * 100_000, {"item": [ask()]},
            dict(good, info={"schema": SCHEMA.replace("v2.1.0", "v2.0.0")}), dict(good, item={}),
            self.collection({"name": FAKE}), self.collection(None), self.collection(dict(ask(), item=[])),
            self.collection({"request": None}), json.dumps(good) + " " * 2**20,
        ]:
            with self.subTest(content=str(content)[:80]):
                self.assertIn("expected a local Postman Collection v2.1 JSON file", self.load(content, code=2)[0])

    def test_other_sources_and_existing_files_are_refused(self):
        for args in [("--from-openapi", ROOT / "examples/openapi.yml"), ("--route", "/a"), ("--include-tag", "a")]:
            with self.subTest(args=args):
                self.load(self.collection(ask()), *args, code=2)
        self.config.write_text("original")
        self.run_main("init", "--from-postman", self.source, "--output", self.config, code=2)
        self.assertEqual(self.config.read_text(), "original")


if __name__ == "__main__":
    unittest.main()
