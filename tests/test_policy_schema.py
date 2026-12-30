"""Hold docs/gate-v1.schema.json to the parser: both must accept and reject the same policies."""
import contextlib
import io
import json
import tempfile
import unittest
from itertools import combinations
from pathlib import Path

from jsonschema import Draft202012Validator

from http_release_gate.setup_policy import generate
from http_release_gate.suite import _FIELDS, Endpoint, parse_policy, parse_readiness, read_yaml

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / "docs/gate-v1.schema.json").read_text(encoding="utf-8"))
FIELDS = SCHEMA["$defs"]["endpoint"]["properties"]
INTEGERS = ("samples", "min-pct", "max-p95-ms", "max-p99-ms", "timeout-ms", "min-items", "max-items")

# Every value is tried on every field.
VALUES = [
    None, True, False, [], {}, [200], [200, 204], [200] * 10, [200] * 11, [99], ["200"], [True],
    -1, 0, 1, 2, 99, 100, 101, 599, 600, 60000, 60001, 65535, 65536, 3600000, 3600001,
    100.0, 0.5, 0.29, 0.001, 99.99, 99.995, -0.5, float("inf"), float("nan"),
    "", " ", "a", "1", "-1", "01", "099", "99.99", "99.999", "100", "0.5", ".5", "5.", "1000", "+1", "a" * 64, "a" * 65, "é", "a\tb",
    "/", "/a?b=c&d=[1]", "//a", "/a b", "/a#b", "/a\\b", "/a%2Fb", "/a%2", "/é", "/a\x7f",
    "a/b", "application/json", "text/html; charset=utf-8", "a/b/c", "X-Request-Id", "X Id", "X:Id",
    "string", "integer", "number", "boolean", "null", "object", "array", "Array",
    "true", "True", '"ready"', "ready", '"a\\u00e9\\n"', '"a\\x"', '"a', " 2 ", "-0.5e+3", "1e999", "NaN", "Infinity", "[1]", '{"a":1}',
]
# Valid values by field: every pair of fields is tried, with and without require-key.
VALID = {
    "name": ["health"], "samples": [5], "min-pct": [90], "max-p95-ms": [5], "max-p99-ms": [5], "max-error-pct": [1, "0.5"],
    "timeout-ms": [5], "expect-json": ["1"], "expect-type": ["integer", "array"], "expect-status": [200, [200, 201]],
    "min-items": [0, 2], "max-items": [1], "expect-content-type": ["a/b"], "require-header": ["X-Id"],
}
# What the schema cannot say. docs/usage.md lists the same for users.
CLI_ONLY = {
    *(f"{field}: 100.0" for field in (*INTEGERS, "expect-status", "port", "policy timeout-ms")),    # 100.0 is a JSON integer
    "max-error-pct: 0.001", "max-error-pct: nan",                                   # a number has two decimals at most
    "expect-json: '1e999'",                                                         # finite once read
    "expect-json: '1', expect-type: 'array'",                                       # the value fits the type
    "min-items: 2, max-items: 1",                                                   # one number against another
}


def policy(row, **top):
    return {"port": 8001, "endpoints": [{"route": "/a", **row}], **top}


def parser_accepts(value):
    try:
        parse_policy(value)
    except ValueError:
        return False
    return True


class PolicySchemaTests(unittest.TestCase):
    def setUp(self):
        self.accepts = Draft202012Validator(SCHEMA).is_valid

    def both(self, value, expected):
        self.assertEqual((parser_accepts(value), self.accepts(value)), (expected, expected), value)

    def test_the_schema_is_valid_and_knows_the_parsers_fields(self):
        Draft202012Validator.check_schema(SCHEMA)
        self.assertEqual(set(FIELDS), _FIELDS)
        self.assertTrue(all(field.get("description") for field in [*FIELDS.values(), *SCHEMA["properties"].values()]))

    def test_parser_and_schema_disagree_only_where_documented(self):
        cases = {}
        for value in VALUES:
            cases[f"port: {value!r}"] = policy({}, port=value)
            cases[f"policy timeout-ms: {value!r}"] = policy({}, **{"timeout-ms": value})
            for field in FIELDS:
                key = {} if field == "require-key" else {"require-key": "a"}
                cases[f"{field}: {value!r}"] = policy({**key, field: value})
        for one, two in combinations(VALID, 2):
            for a in VALID[one]:
                for b in VALID[two]:
                    row = {one: a, two: b}
                    cases[f"{one}: {a!r}, {two}: {b!r}"] = policy({**row, "require-key": "a"})
                    cases[f"{one}: {a!r}, {two}: {b!r} alone"] = policy(row)
        verdicts = {name: (parser_accepts(value), self.accepts(value)) for name, value in cases.items()}
        self.assertEqual({name for name, (parser, schema) in verdicts.items() if parser != schema}, CLI_ONLY)
        self.assertFalse([name for name in CLI_ONLY if verdicts[name][0]], "the parser is the strict side")
        for field in FIELDS:
            seen = {parser for name, (parser, _) in verdicts.items() if name.startswith(f"{field}: ")}
            self.assertEqual(seen, {True, False}, f"add a value for {field} that the parser accepts and one it rejects")

    def test_the_root_and_the_number_of_endpoints(self):
        for count, expected in ((0, False), (1, True), (20, True), (21, False)):
            self.both({"port": 8001, "endpoints": [{"route": "/a"}] * count}, expected)
        for value in ({}, [], None, {"port": 8001}, {"endpoints": [{"route": "/a"}]}, policy({}, extra=1),
                      {"port": 8001, "endpoints": {"route": "/a"}}, {"port": 8001, "endpoints": ["/a"]}):
            self.both(value, False)

    def test_the_readiness_section(self):
        for value in VALUES:
            for field, limits in (("retries", (0, 30)), ("delay-ms", (50, 5000))):
                expected = type(value) is int and limits[0] <= value <= limits[1]
                if value != 100.0 or type(value) is int:  # 100.0 is a JSON integer
                    self.both(policy({}, readiness={"route": "/ready", field: value}), expected)
            self.both(policy({}, readiness=value), False)
            self.both(policy({}, readiness={"route": value}), value in ("/", "/a?b=c&d=[1]", "/a%2Fb"))
        for field, edges in (("retries", (30, 31)), ("delay-ms", (50, 49)), ("delay-ms", (5000, 5001))):
            for value, expected in zip(edges, (True, False)):
                self.both(policy({}, readiness={"route": "/ready", field: value}), expected)
        self.both(policy({}, readiness={"route": "/ready", "retry": 1}), False)
        section = SCHEMA["properties"]["readiness"]["properties"]
        ready = parse_readiness(policy({}, readiness={"route": "/ready"}))
        self.assertEqual((ready.retries, ready.delay_ms), (section["retries"]["default"], section["delay-ms"]["default"]))

    def test_a_typo_an_invalid_status_and_a_missing_route_are_rejected(self):
        for row in ({"route": "/a", "max-p59-ms": 250}, {"route": "/a", "expect-status": 700}, {"samples": 5}):
            self.both({"port": 8001, "endpoints": [row]}, False)

    def test_the_shown_defaults_are_the_parsers(self):
        _, [endpoint] = parse_policy(policy({}))
        self.assertEqual(endpoint, Endpoint(
            "/a", FIELDS["samples"]["default"], FIELDS["min-pct"]["default"], None, SCHEMA["properties"]["timeout-ms"]["default"],
            None, expected_statuses=(FIELDS["expect-status"]["default"],)))

    def test_the_example_policies_and_generated_ones_are_valid(self):
        with tempfile.TemporaryDirectory() as temp:
            for name, options in (("full.yml", ["--ready", "/health", "--require-key", "products", "--max-p95-ms", "300"]),
                                  ("openapi.yml", ["--from-openapi", str(ROOT / "examples/openapi.yml")])):
                with contextlib.redirect_stdout(io.StringIO()):
                    generate([*options, "--output", str(Path(temp) / name)])
            for file in (ROOT / "examples/gate.yml", ROOT / "examples/starter-gate.yml", *sorted(Path(temp).iterdir())):
                with self.subTest(file=file.name):
                    self.both(read_yaml(file), True)


if __name__ == "__main__":
    unittest.main()
