"""Stable summaries without URLs, response bodies, user labels or assertion values."""
import argparse
import json
import math
import re
import sys
from decimal import Decimal

from .request import reject_constant

CHECK_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")


def check_id(value):
    """Validate an opt-in, bounded non-sensitive logical check identifier."""
    if type(value) is not str or not CHECK_ID_RE.fullmatch(value):
        raise ValueError(
            "check-id must be 1-64 ASCII characters starting with a letter or digit "
            "(letters, digits, '.', '_' or '-')"
        )
    return value


def summary(report):
    """One row per measured service. A failed readiness probe has no timings."""
    return {
        "decision": report["decision"],
        "samples": report["samples"],
        "successes": report["outcomes"].get("ok", 0),
        "success_pct": report["success_pct"],
        "p95_ms": report["p95_ms"],
        "p99_ms": report.get("p99_ms"),
        "minimum_pct": report["minimum_pct"],
        "max_p95_ms": report["max_p95_ms"],
        "max_p99_ms": report.get("max_p99_ms"),
    }


def versioned(report, args):
    result = {"schema_version": 1, "decision": report["decision"], "enforced": not args.report_only}
    if "endpoints" in report:
        if "readiness" in report:
            result["readiness"] = {key: report["readiness"][key] for key in ("outcome", "attempts")}
        return dict(result, kind="suite", checks=[summary(row) for row in report["endpoints"]])
    settings = {"method": args.method, "https": args.https, "keep_alive": args.keep_alive,
                "workers": args.concurrency or 1, "timeout_ms": args.timeout_ms or 2000}
    if args.deadline_ms is not None:
        settings["deadline_ms"] = args.deadline_ms
    if args.warm_up:
        settings["warm_up"] = args.warm_up
    if "baseline" in report:
        return dict(result, kind="comparison", settings=settings,
                    checks=[summary(report["baseline"]), summary(report)],
                    drop_pp=report["drop_pp"], max_drop_pp=report["max_drop_pp"],
                    p95_delta_ms=report.get("p95_delta_ms"),
                    max_p95_increase_ms=report.get("max_p95_increase_ms"))
    label = getattr(args, "check_id", None)
    if label is not None:
        result["check_id"] = check_id(label)
    return dict(result, kind="single", settings=settings, checks=[summary(report)])


def write_versioned(filename, report, args):
    """Save the stable summary without replacing existing evidence."""
    data = json.dumps(versioned(report, args), sort_keys=True, allow_nan=False) + "\n"
    with open(filename, "x", encoding="utf-8") as output:
        output.write(data)


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


def _number(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def _validate(data):
    if (type(data) is not dict or type(data["schema_version"]) is not int or data["schema_version"] != 1
            or data["kind"] != "single" or type(data["checks"]) is not list or len(data["checks"]) != 1
            or type(data["enforced"]) is not bool or data["decision"] not in ("pass", "block")):
        raise ValueError
    label = check_id(data["check_id"]) if "check_id" in data else None
    settings = data["settings"]
    if (type(settings) is not dict or settings["method"] not in ("GET", "HEAD", "POST")
            or type(settings["https"]) is not bool or type(settings["keep_alive"]) is not bool
            or type(settings["workers"]) is not int or not 1 <= settings["workers"] <= 8
            or type(settings["timeout_ms"]) is not int or not 1 <= settings["timeout_ms"] <= 60000
            or "deadline_ms" in settings and (type(settings["deadline_ms"]) is not int
                                              or not 1 <= settings["deadline_ms"] <= 3600000)
            or "warm_up" in settings and (type(settings["warm_up"]) is not int
                                          or not 1 <= settings["warm_up"] <= 20)):
        raise ValueError
    row = data["checks"][0]
    n, ok = row["samples"], row["successes"]
    if (type(n) is not int or not settings["workers"] <= n <= 100
            or type(ok) is not int or not 0 <= ok <= n or row["decision"] != data["decision"]
            or not _number(row["success_pct"]) or row["success_pct"] != round(100 * ok / n, 2)
            or not _number(row["minimum_pct"]) or not 0 < row["minimum_pct"] <= 100
            or not _number(row["p95_ms"])):
        raise ValueError
    failed = 100 * ok < Decimal(str(row["minimum_pct"])) * n
    for field in ("p95_ms", "p99_ms"):
        limit = row["max_" + field]
        measured = row[field]
        if limit is None:
            if field == "p99_ms" and measured is not None:
                raise ValueError
        else:
            if type(limit) is not int or limit < 1 or not _number(measured):
                raise ValueError
            failed |= measured > limit
    if row["p99_ms"] is not None and row["p99_ms"] < row["p95_ms"]:
        raise ValueError
    if failed and row["decision"] == "pass":
        raise ValueError
    return row, settings, label


def read_report(filename):
    try:
        with open(filename, "rb") as source:
            raw = source.read(65537)
        if len(raw) > 65536:
            raise ValueError
        return _validate(json.loads(raw, object_pairs_hook=_unique, parse_constant=reject_constant))
    except (KeyError, TypeError, IndexError, OSError, OverflowError, RecursionError, ValueError):
        raise ValueError("expected a complete json-v1 single check with measured samples (64 KiB maximum)") from None


def compare_files(argv):
    parser = argparse.ArgumentParser(prog="http-release-gate compare", allow_abbrev=False,
                                     description="Compare two saved json-v1 checks without HTTP traffic.")
    parser.add_argument("baseline")
    parser.add_argument("candidate")
    parser.add_argument("--max-drop-pp", type=int, default=0)
    parser.add_argument("--max-p95-increase-ms", type=int)
    parser.add_argument("--format", choices=("text", "json"), default="text")
    parser.add_argument("--report-only", action="store_true")
    args = parser.parse_args(argv)
    if not 0 <= args.max_drop_pp <= 100 or (args.max_p95_increase_ms is not None and args.max_p95_increase_ms < 0):
        parser.error("expected 0 to 100 percentage points and a nonnegative p95 allowance")
    try:
        old, before, old_id = read_report(args.baseline)
        new, after, new_id = read_report(args.candidate)
    except ValueError as exc:
        parser.error(str(exc))
    if old_id != new_id:
        parser.error("check_id values must match (both present and equal, or both absent)")
    if before != after or any(old[k] != new[k] for k in ("samples", "minimum_pct", "max_p95_ms", "max_p99_ms")):
        parser.error("sample counts, limits and request settings must match")
    delta = Decimal(str(new["p95_ms"])) - Decimal(str(old["p95_ms"]))
    difference = 100 * (new["successes"] - old["successes"])
    reasons = [name for name, row in (("baseline", old), ("candidate", new)) if row["decision"] == "block"]
    if -difference > args.max_drop_pp * old["samples"]:
        reasons.append("success_drop")
    if args.max_p95_increase_ms is not None and delta > args.max_p95_increase_ms:
        reasons.append("p95_increase")
    result = {"decision": "block" if reasons else "pass", "enforced": not args.report_only,
              "success_delta_pp": round(difference / old["samples"], 2), "p95_delta_ms": float(delta),
              "max_drop_pp": args.max_drop_pp, "max_p95_increase_ms": args.max_p95_increase_ms, "reasons": reasons}
    if args.format == "json":
        print(json.dumps(result, sort_keys=True))
    else:
        label = "WOULD BLOCK" if reasons and args.report_only else result["decision"].upper()
        print(f"{label}  Success {result['success_delta_pp']:+} pp  p95 {delta:+} ms")
        if reasons:
            print("Reason  " + ", ".join(reasons))
    if reasons and args.report_only:
        print("Warning: saved reports would block this build.", file=sys.stderr)
    return int(bool(reasons) and not args.report_only)
