"""Replay two k6 policies on recorded runs of earlier releases. Nothing here is made up."""

import re

from http_release_gate.report import markdown_table
from http_release_gate.review import (
    INVALID,
    NAME,
    Mismatch,
    case,
    code,
    k6,
    observations,
    pair,
    parse_manifest,
    read_config,
    require,
    show,
)

# On top of the limits of a single run.
MAX_RUNS, MAX_REQUESTS, MAX_TOTAL = 50, 100_000, 128 * 1024**2
CHANGES = {
    "NEWLY_ACCEPTED": "newly accepted",
    "NEWLY_BLOCKED": "newly blocked",
    "SAME_DECISION": "same decision",
    "INVALID": "invalid",
}
PROBLEMS = {
    "missing_evidence": "there is no readable evidence",
    "hash_mismatch": "the evidence has another hash than the manifest",
    "invalid_evidence": "the evidence is incomplete or unsupported",
}


def read_history(path, check):
    """The release and the manifest of each run. The file says which bytes count as evidence, so it has to be trusted."""
    data = read_config(path)
    require(set(data) == {"version", "runs"} and type(data["version"]) is int and data["version"] == 1)
    require(type(data["runs"]) is list and 1 <= len(data["runs"]) <= MAX_RUNS)
    runs = {}
    for run in data["runs"]:
        require(type(run) is dict and set(run) == {"release", "manifest"})
        release = run["release"]
        require(type(release) is str and re.fullmatch(NAME, release) and release not in runs)
        runs[release] = parse_manifest(run["manifest"], check)
    # The same bytes under two releases would count one run twice.
    require(len({manifest["sha256"] for manifest in runs.values()}) == len(runs))
    require(sum(manifest["count"] for manifest in runs.values()) <= MAX_REQUESTS)
    return runs


def measured_runs(runs, folder):
    """The values and the number of failures of each run, or None and why it has none."""
    files = {release: folder / f"{release}.ndjson" for release in runs}
    require(sum(file.stat().st_size for file in files.values() if file.is_file()) <= MAX_TOTAL)
    for release, manifest in runs.items():
        observed, problem = None, None
        try:
            observed = observations(files[release], manifest["count"], manifest)[:2]
        except Mismatch:
            problem = "hash_mismatch"
        except OSError:
            problem = "missing_evidence"
        except INVALID:
            problem = "invalid_evidence"
        yield release, observed, problem


def replay(base, proposed, history, check, folder):
    """Both decisions for each run. A run that cannot be compared is listed as such, never as a decision."""
    runs = read_history(history, check)
    configs = [read_config(path) for path in (base, proposed)]
    policies = {release: [k6(config, run["count"]) for config in configs] for release, run in runs.items()}
    rows = []
    for release, observed, problem in measured_runs(runs, folder):
        result = {"change": "INVALID", "base": None, "proposed": None, "restorations": []}
        if observed is not None:
            result = case(pair(*policies[release], *observed))
        rows.append({"release": release} | result | {"problem": problem})
    totals = {change.lower(): sum(row["change"] == change for row in rows) for change in CHANGES}
    if totals["invalid"]:
        review = "INCOMPLETE"
    else:
        review = "REVIEW" if totals["newly_accepted"] else "NO_RELAXATION_FOUND"
    return {
        "schema_version": 1,
        "engine": "k6",
        "review": review,
        "authorizes_deployment": False,
        "check": check,
        "totals": totals,
        "runs": rows,
    }


def summary(totals):
    return ", ".join(f"{totals[change.lower()]} {text}" for change, text in CHANGES.items())


def show_history(result):
    print(f"{result['review']} | k6 | {len(result['runs'])} recorded runs of {result['check']} | policy review only")
    for row in result["runs"]:
        why = "" if row["problem"] is None else f" | {PROBLEMS[row['problem']]}"
        print(f"\n{row['release']} | {row['change']}{why}")
        if row["problem"] is None:
            show(row)
    print(f"\nRuns: {summary(result['totals'])}.")
    print("Only these runs were compared. Keep your actual test and deployment checks.")


def markdown_history(result):
    """A summary for a CI job page, with one row for each run."""
    headline, text = {
        "INCOMPLETE": ("incomplete", "Not every run could be compared, so this is no result for the whole history."),
        "REVIEW": ("REVIEW", "The proposed policy accepts a recorded run that the base policy blocks."),
        "NO_RELAXATION_FOUND": ("no relaxation found", "No recorded run is accepted by the proposed policy alone."),
    }[result["review"]]
    rows, notes = [], []
    for row in result["runs"]:
        cells = [""] * 5
        if row["problem"] is None:
            measured = row["base"]
            cells = [
                ": ".join([row[side]["decision"], *filter(None, [", ".join(row[side]["violated"])])])
                for side in ("base", "proposed")
            ]
            cells += [f"{measured['failures']}/{measured['count']}"]
            cells += [f"{measured[name]:.6g} ms" for name in ("p95_ms", "p99_ms")]
        else:
            notes.append(f"- {code(row['release'])}: {PROBLEMS[row['problem']]}.")
        if row["change"] == "NEWLY_ACCEPTED":
            what = " or only ".join(map(code, row["restorations"]))
            notes.append(
                f"- {code(row['release'])}: "
                + (f"restoring only {what} blocks it." if what else "no single setting blocks it.")
            )
        rows.append([code(row["release"]), CHANGES[row["change"]], *cells])
    return "\n\n".join(
        [
            f"### Policy replay: {headline}",
            f"{text} Recorded runs of the check {code(result['check'])}: {summary(result['totals'])}.",
            markdown_table(["Release", "Change", "Base", "Proposed", "Failures", "p95", "p99"], rows),
            *(["\n".join(notes)] if notes else []),
            "Only these runs were compared. This summary never approves a deployment.",
        ]
    )
