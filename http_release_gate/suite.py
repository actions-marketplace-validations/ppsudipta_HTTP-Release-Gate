"""Bounded YAML policies and JUnit evidence. Never copy request data into reports."""
import argparse
import json
import math
from dataclasses import dataclass
from xml.etree import ElementTree as ET

from .request import header_checks, item_bound, parse_error_budget, path, reject_constant, validate_field_type


@dataclass(frozen=True)
class Endpoint:
    route: str
    samples: int
    minimum: int
    budget: int | None
    timeout: int
    key: str | None
    expected: tuple = ()
    expected_statuses: tuple[int, ...] = (200,)
    name: str | None = None
    min_items: int | None = None
    max_items: int | None = None
    content_type: str | None = None
    required_header: str | None = None
    expected_type: str | None = None
    max_p99_ms: int | None = None
    max_error_bps: int | None = None


@dataclass(frozen=True)
class Readiness:
    """One check before the first measured request. It never enters the statistics."""
    route: str
    timeout: int
    retries: int = 0
    delay_ms: int = 250


def assertion(value):
    try:
        item = json.loads(value, parse_constant=reject_constant)
    except (ValueError, RecursionError):
        raise ValueError("expect-json must be a JSON scalar") from None
    if type(item) in (dict, list) or (type(item) is float and not math.isfinite(item)):
        raise ValueError("expect-json must be a finite JSON scalar")
    return (item,)  # Distinguish an assertion of null from no assertion.


def integer(value, field, maximum, minimum=1):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{field} must be an integer from {minimum} to {maximum}")
    return value


def read_yaml(filename, *, limit=65536, openapi=False):
    try:
        import yaml
    except ImportError:
        raise ValueError("YAML requires PyYAML. Install the CLI with pipx or install PyYAML>=6.0.2") from None

    class Loader(yaml.SafeLoader):
        def construct_mapping(self, node, deep=False):
            mapping = super().construct_mapping(node, deep)
            if openapi:
                mapping = {str(k) if type(k) is int else k: v for k, v in mapping.items()}
            if len(mapping) != len(node.value) or any(type(k) is not str for k in mapping):
                raise ValueError("use unique string keys")
            return mapping

    try:
        with open(filename, "rb") as source:
            raw = source.read(limit + 1)
        if len(raw) > limit:
            raise ValueError("file too large")
        for token in yaml.scan(raw):
            if isinstance(token, (yaml.tokens.AliasToken, yaml.tokens.AnchorToken, yaml.tokens.TagToken)):
                raise TypeError("aliases, anchors and explicit tags are unsupported")
        cfg = yaml.load(raw, Loader=Loader)
    except (OSError, yaml.YAMLError, ValueError, OverflowError, RecursionError, TypeError):
        raise ValueError(f"invalid YAML file, duplicate field or unsupported syntax ({limit // 1024} KiB maximum)") from None
    return cfg


def load_policy(filename):
    return parse_policy(read_yaml(filename))


def parse_readiness(cfg):
    """The optional readiness section of a policy, with the limits of --ready-retries and --ready-retry-delay-ms."""
    if "readiness" not in cfg:
        return None
    row = cfg["readiness"]
    if type(row) is not dict or set(row) - {"route", "retries", "delay-ms"} or type(row.get("route")) is not str:
        raise ValueError("readiness needs a route, with optional retries and delay-ms")
    try:
        route = path(row["route"])
    except argparse.ArgumentTypeError as exc:
        raise ValueError(f"readiness: {exc}") from None
    return Readiness(route, integer(cfg.get("timeout-ms", 2000), "timeout-ms", 60000),
                     integer(row.get("retries", 0), "readiness retries", 30, 0),
                     integer(row.get("delay-ms", 250), "readiness delay-ms", 5000, 50))


def parse_policy(cfg):
    if type(cfg) is not dict or set(cfg) - {"port", "timeout-ms", "readiness", "endpoints"}:
        raise ValueError("expected port, optional timeout-ms, optional readiness and endpoints")
    port = integer(cfg.get("port"), "port", 65535)
    timeout = integer(cfg.get("timeout-ms", 2000), "timeout-ms", 60000)
    parse_readiness(cfg)
    rows = cfg.get("endpoints")
    if type(rows) is not list or not 1 <= len(rows) <= 20:
        raise ValueError("provide 1 to 20 endpoints")
    endpoints = []
    for index, row in enumerate(rows, 1):
        try:
            endpoints.append(parse_endpoint(row, timeout))
        except ValueError as exc:
            raise ValueError(f"endpoint {index}: {exc}") from None
    return port, endpoints


_FIELDS = {"name", "route", "samples", "min-pct", "max-p95-ms", "max-p99-ms", "max-error-pct", "timeout-ms",
          "require-key", "expect-json", "expect-type", "expect-status", "min-items", "max-items",
          "expect-content-type", "require-header"}


def _parse_yaml_error_budget(raw) -> int:
    if type(raw) is int or type(raw) is float and math.isfinite(raw):
        text = str(raw)
    elif type(raw) is str:
        text = raw
    else:
        raise ValueError("max-error-pct must be a percentage from 0 to 99.99")
    return parse_error_budget(text)


def parse_endpoint(row, timeout):
    if type(row) is not dict or type(row.get("route")) is not str:
        raise ValueError("route must be a string")
    if set(row) - _FIELDS:
        from difflib import get_close_matches
        match = get_close_matches(min(set(row) - _FIELDS), sorted(_FIELDS), n=1, cutoff=0.75)
        hint = f" (check {match[0]})" if match else ""
        raise ValueError("unsupported endpoint field" + hint)
    name = row.get("name")
    if "name" in row and (type(name) is not str or not name or not name.isascii() or not name.isprintable() or len(name) > 64):
        raise ValueError("endpoint name must be a nonempty printable ASCII string of at most 64 characters")
    try:
        route = path(row["route"])
    except argparse.ArgumentTypeError as exc:
        raise ValueError(str(exc)) from None
    key = row.get("require-key")
    if "require-key" in row and (type(key) is not str or not key):
        raise ValueError("require-key must be a nonempty string")
    expected = ()
    if "expect-json" in row:
        if not key or type(row["expect-json"]) is not str:
            raise ValueError("expect-json requires require-key and a quoted JSON scalar")
        expected = assertion(row["expect-json"])
    min_items = item_bound(row["min-items"], "min-items") if "min-items" in row else None
    max_items = item_bound(row["max-items"], "max-items") if "max-items" in row else None
    if (min_items is not None or max_items is not None) and not key:
        raise ValueError("min-items and max-items require require-key")
    if (min_items is not None or max_items is not None) and expected:
        raise ValueError("expect-json checks a scalar and cannot be combined with array bounds")
    if min_items is not None and max_items is not None and min_items > max_items:
        raise ValueError("min-items cannot be greater than max-items")
    expected_type = row.get("expect-type")
    if "expect-type" in row:
        validate_field_type(expected_type, key, expected, min_items, max_items)
    expected_statuses = (200,)
    if "expect-status" in row:
        raw_status = row["expect-status"]
        if type(raw_status) is int:
            if not 100 <= raw_status <= 599:
                raise ValueError("expect-status must be between 100 and 599")
            expected_statuses = (raw_status,)
        elif type(raw_status) is list and 1 <= len(raw_status) <= 10 and all(type(s) is int and 100 <= s <= 599 for s in raw_status):
            expected_statuses = tuple(raw_status)
        else:
            raise ValueError("expect-status must be an integer or list of 1 to 10 status codes (100-599)")
    if "min-pct" in row and "max-error-pct" in row:
        raise ValueError("choose min-pct or max-error-pct")
    budget = integer(row["max-p95-ms"], "max-p95-ms", 3600000) if "max-p95-ms" in row else None
    max_p99 = integer(row["max-p99-ms"], "max-p99-ms", 3600000) if "max-p99-ms" in row else None
    max_error_bps = _parse_yaml_error_budget(row["max-error-pct"]) if "max-error-pct" in row else None
    if any(k in row and row[k] is None for k in ("expect-content-type", "require-header")):
        raise ValueError("expect-content-type and require-header must be strings")
    media, header = header_checks(row.get("expect-content-type"), row.get("require-header"))
    return Endpoint(route, integer(row.get("samples", 20), "samples", 100),
                    integer(row.get("min-pct", 95), "min-pct", 100), budget,
                    integer(row.get("timeout-ms", timeout), "timeout-ms", 60000),
                    key, expected, expected_statuses, name, min_items, max_items, media, header,
                    expected_type, max_p99, max_error_bps)


def write_junit(filename, reports, readiness=None):
    """One test case per check. With a suite's readiness there is one more, and work that it stopped is skipped."""
    ready = readiness is None or readiness["outcome"] == "ok"
    failed = sum(item["decision"] != "pass" for item in reports) if ready else 1
    root = ET.Element("testsuite", name="HTTP Release Gate", tests=str(len(reports) + (readiness is not None)),
                      failures=str(failed), errors="0", skipped=str(0 if ready else len(reports)))
    if readiness is not None:
        case = ET.SubElement(root, "testcase", classname="http_release_gate", name="readiness")
        if not ready:
            ET.SubElement(case, "failure", message=readiness["explanation"]).text = json.dumps({readiness["outcome"]: readiness["attempts"]})
    for index, item in enumerate(reports, 1):
        if not ready:
            case = ET.SubElement(root, "testcase", classname="http_release_gate",
                                 name=item.get("name") or f"endpoint-{index}")
            ET.SubElement(case, "skipped", message="Not measured: readiness failed")
            continue
        case = ET.SubElement(root, "testcase", classname="http_release_gate",
                             name=item.get("name") or f"endpoint-{index}",
                             time=str(sum(item["durations_ms"]) / 1000))
        if item["decision"] != "pass":
            ET.SubElement(case, "failure", message=item["explanation"]).text = json.dumps(item["outcomes"])
    with open(filename, "xb") as output:
        ET.ElementTree(root).write(output, encoding="utf-8", xml_declaration=True)
