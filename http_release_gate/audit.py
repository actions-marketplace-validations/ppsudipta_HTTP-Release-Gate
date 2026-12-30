"""Record what a policy review examined and decided. The record authenticates nothing and approves nothing."""

import argparse
import hashlib
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from http_release_gate.cli import VERSION
from http_release_gate.history import CHANGES, PROBLEMS, read_history, replay
from http_release_gate.report import markdown_table
from http_release_gate.review import (
    INVALID,
    MISMATCH,
    NAME,
    Mismatch,
    code,
    decode,
    group_option,
    k6,
    manifest_options,
    named_groups,
    native_suite,
    parse_manifest,
    read_config,
    require,
    review,
    review_suite,
    versioned,
)

MAX_REPORT, MAX_FILE, MAX_MANIFEST = 1024**2, 65536, 4096
REVIEW, HISTORY = "policy-review-v1", "policy-history-v1"
LIMITATIONS = {
    "BOUNDED_SEARCH": "The review tried selected cases. A relaxation that it did not find can still be there.",
    "NO_RECORDED_RUN": "No recorded run was compared, so no policy was evaluated.",
    "RECORDED_RUNS_ONLY": "Only the recorded runs were compared. No other case was searched for.",
    "DIGESTS_DO_NOT_AUTHENTICATE": "The digests say which files were read, not who made them.",
    "SUPPLIED_NOT_VERIFIED": "The release, the revision, the run and the approval are copied. Nothing checked them.",
    "NO_DEPLOYMENT_DECISION": "This record approves no policy and no deployment, and does not say that one took place.",
}


class Unsupported(ValueError):
    pass


class Different(ValueError):
    pass


def read(path, limit):
    with open(path, "rb") as f:
        raw = f.read(limit + 1)
    require(len(raw) <= limit)
    return raw


def report_format(report):
    """Which report of version 1 this is. The comparison with a new one judges the rest of it."""
    if type(report.get("schema_version")) is int and report["schema_version"] == 1:
        if "findings" in report:
            return REVIEW
        if "runs" in report and "mutations" not in report:
            return HISTORY
    raise Unsupported


def repeat(kind, engine, files, args):
    """The report that this version makes of the files, and the manifest of each recorded run by its release."""
    policies, manifest = (files["base"], files["proposed"]), files.get("manifest")
    given = [option is not None for option in (manifest, args.check, args.evidence)]
    require(all(given) or not any(given))
    if kind == HISTORY:
        require(all(given) and args.count is None and not args.group)
        runs = read_history(manifest, args.check)
        return replay(*policies, manifest, args.check, args.evidence), runs
    if engine == "hrg":
        require(not any(given) and args.count is None and not args.group)
        matches = native_suite(*policies)
        return versioned(review_suite(matches), matches[0][0]), {}
    runs, count = {}, args.count
    if manifest is not None:
        manifest = runs[None] = parse_manifest(read_config(manifest), args.check)
        if count not in (None, manifest["count"]):
            raise Mismatch
        count = manifest["count"]
    require(count is not None)
    groups = named_groups(args.group, count)
    old, new = (k6(read_config(file), count, groups) for file in policies)
    return versioned(review(old, new, args.evidence, manifest, groups), {"base": 1, "proposed": 1}), runs


def same(a, b):
    # As text, since True == 1 in Python.
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def counts(changes, names):
    return {name.lower(): changes.count(name) for name in names}


def audit(args):
    supplied = {name: getattr(args, name) for name in ("release", "revision", "run", "approval")}
    for name, value in supplied.items():
        require(value is None or re.fullmatch("[0-9a-f]{40}|[0-9a-f]{64}" if name == "revision" else NAME, value))
    raw = {"report": read(args.report, MAX_REPORT)}
    try:
        report = decode(raw["report"])
    except INVALID:
        raise Unsupported from None
    kind = report_format(report)
    raw |= {"base": read(args.base, MAX_FILE), "proposed": read(args.proposed, MAX_FILE)}
    if args.manifest is not None:
        raw["manifest"] = read(args.manifest, MAX_FILE if kind == HISTORY else MAX_MANIFEST)
    with TemporaryDirectory() as folder:
        # Each file is read once: the bytes that are parsed are the bytes that were hashed.
        files = {name: Path(folder, name) for name in raw}
        for name, file in files.items():
            file.write_bytes(raw[name])
        again, manifests = repeat(kind, report.get("engine"), files, args)
        # `evaluate` refuses a policy without a rule, so its PASS is no decision about a release.
        rules = {}
        if manifests:
            rules = {side: bool(read_config(files[side])["thresholds"]) for side in ("base", "proposed")}
    if not same(report, again):
        raise Different

    findings = again.get("findings", [])
    if kind == HISTORY:
        rows = again["runs"]
    else:
        rows = [{"release": None, "problem": None} | row["recorded"] for row in findings if row["recorded"]]
    evaluations = [
        {
            "release": row["release"],
            "evidence_sha256": manifests[row["release"]]["sha256"],
            "requests": manifests[row["release"]]["count"],
            "change": row["change"],
        }
        | {
            side: {"decision": row[side]["decision"] if rules[side] else None, "violated": row[side]["violated"]}
            for side in ("base", "proposed")
        }
        for row in rows
        if row["problem"] is None
    ]
    made_up = [case["change"] for row in findings for case in row["synthetic"]]
    limits = ["RECORDED_RUNS_ONLY"] if kind == HISTORY else ["BOUNDED_SEARCH", *([] if rows else ["NO_RECORDED_RUN"])]
    return {
        "schema_version": 1,
        "kind": "policy-audit",
        "tool": {"name": "http-release-gate", "version": VERSION},
        "deployment": "NOT_AUTHORIZED",
        "authorizes_deployment": False,
        "report_format": kind,
        "check": args.check,
        "sha256": {
            name: hashlib.sha256(raw[name]).hexdigest() if name in raw else None
            for name in ("report", "base", "proposed", "manifest")
        },
        "review": {
            "engine": again["engine"],
            "result": again["review"],
            "recorded": counts([row["change"] for row in rows], CHANGES) if rows else None,
            "synthetic": None if kind == HISTORY else counts(made_up, ("NEWLY_ACCEPTED", "NEWLY_BLOCKED")),
            "findings": [
                {name: row[name] for name in ("match", "base_position", "proposed_position", "review")}
                for row in findings
            ],
        },
        "evaluations": evaluations,
        "invalid_inputs": [
            {name: row[name] for name in ("release", "problem")} for row in rows if row["problem"] is not None
        ],
        "supplied": {"verified": False} | supplied,
        "limitations": [*limits, *list(LIMITATIONS)[3:]],
    }


def decision(row):
    return ": ".join([row["decision"] or "not evaluated", *filter(None, [", ".join(row["violated"])])])


def summary(record, style):
    """The parts of a record as tables, for both kinds of text. `style` marks what came from outside."""

    def total(changes):
        return ", ".join(f"{n} {name.replace('_', ' ')}" for name, n in changes.items()) if changes else "none"

    found, supplied = record["review"], record["supplied"]
    facts = [["Deployment", record["deployment"]], ["Review", f"{found['result']} ({found['engine']})"]]
    facts += [["Recorded runs", total(found["recorded"])]]
    if found["synthetic"] is not None:
        facts += [["Made-up cases", total(found["synthetic"])]]
    if len(found["findings"]) > 1:
        matches = [row["match"] for row in found["findings"]]
        facts += [["Endpoints", total(counts(matches, ("MATCHED", "REMOVED", "ADDED")))]]
    if record["check"] is not None:
        facts += [["Check", style(record["check"])]]
    facts += [["Tool", f"{record['tool']['name']} {record['tool']['version']}"], ["Report", record["report_format"]]]
    yield ["Verified", ""], facts
    yield ["File", "SHA-256"], [[name, digest] for name, digest in record["sha256"].items() if digest]
    if record["evaluations"]:
        yield (
            ["Release", "Requests", "Base", "Proposed", "SHA-256 of the evidence"],
            [
                [
                    "-" if row["release"] is None else style(row["release"]),
                    str(row["requests"]),
                    decision(row["base"]),
                    decision(row["proposed"]),
                    row["evidence_sha256"],
                ]
                for row in record["evaluations"]
            ],
        )
    if record["invalid_inputs"]:
        rows = [[style(row["release"]), PROBLEMS[row["problem"]]] for row in record["invalid_inputs"]]
        yield ["Invalid run", "Why"], rows
    given = [[name, style(supplied[name])] for name in supplied if name != "verified" and supplied[name] is not None]
    yield ["Supplied, not verified", ""], given or [["none", ""]]


def show(record):
    print("AUDIT RECORD")
    for head, rows in summary(record, str):
        widths = [max(map(len, column)) for column in zip(head, *rows)]
        print()
        for line in [head, *rows]:
            print("  ".join(text.ljust(width) for text, width in zip(line, widths)).rstrip())
    print()
    for name in record["limitations"]:
        print(LIMITATIONS[name])


def markdown(record):
    return "\n\n".join(
        [
            "### Policy audit record",
            *(markdown_table(head, rows) for head, rows in summary(record, code)),
            "\n".join(f"- {LIMITATIONS[name]}" for name in record["limitations"]),
        ]
    )


def main(argv):
    p = argparse.ArgumentParser(prog="http-release-gate audit", description=__doc__, allow_abbrev=False)
    p.add_argument("report", type=Path, help="Output of review k6, gate or history with --format json-v1")
    p.add_argument("base", type=Path, help="The base policy of that review")
    p.add_argument("proposed", type=Path, help="The proposed policy of that review")
    p.add_argument("--count", type=int, help="The --count of a k6 review without --manifest")
    p.add_argument("--evidence", type=Path, help="The evidence of that review (needs --manifest and --check)")
    group_option(p)
    manifest_options(p)
    p.add_argument("--release", metavar="ID", help="Release to name in the record (not verified)")
    p.add_argument("--revision", metavar="SHA", help="Full commit SHA to name in the record (not verified)")
    p.add_argument("--run", metavar="ID", help="CI run to name in the record (not verified)")
    p.add_argument("--approval", metavar="ID", help="Approval given elsewhere, to name in the record (not verified)")
    output = p.add_mutually_exclusive_group()
    output.add_argument("--markdown", action="store_true", help="Print a summary for a CI job page")
    output.add_argument("--format", choices=["json-v1"], help="Print the versioned JSON record")
    args = p.parse_args(argv)
    try:
        record = audit(args)
    except Unsupported:
        p.error("the report is no version 1 report of review k6, gate or history; no record was made")
    except Different:
        p.error(
            "this version finds something else in these files than the report says; no record was made. Give the "
            "options of the review, --manifest and --check included, and use the release that wrote the report"
        )
    except Mismatch:
        p.error(MISMATCH)
    except INVALID:
        p.error("invalid policy, manifest, evidence or option; no record was made (see docs/policy-review.md)")
    if args.format:
        print(json.dumps(record, allow_nan=False, indent=2))
    elif args.markdown:
        print(markdown(record))
    else:
        show(record)
    return 0
