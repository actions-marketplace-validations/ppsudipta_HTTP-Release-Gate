"""Weaken one limit of a k6 policy at a time, in memory, and see which recorded runs notice."""

from dataclasses import replace

from http_release_gate.history import PROBLEMS, measured_runs, read_history
from http_release_gate.report import markdown_table
from http_release_gate.review import MAX_MS, code, k6, read_config, require, verdict

HOW = {
    "INCOMPLETE": "Not every run could be read, so this is no result for the whole history.",
    "GAPS_FOUND": "At least one weaker policy decides like the original on every run.",
    "ALL_DETECTED": "Every supported mutation changes the decision on at least one run.",
}
LIMITS = "The counts are about these runs. They do not say that a limit is right or that the policy is complete."


def mutations(policy):
    """Each limit, removed and then doubled, with the policy that is left. None where there is no looser limit."""
    for rule in policy.rules:
        others = tuple(other for other in policy.rules if other is not rule)
        yield rule, None, replace(policy, rules=others)
        looser = replace(rule, cap=min(2 * rule.cap, 1 if rule.metric == "rate" else MAX_MS))
        yield rule, looser, None if looser.cap == rule.cap else replace(policy, rules=(*others, looser))


def mutate(path, history, check, folder):
    """Every mutation on the same measurements as the original policy. The policy file is only read."""
    runs = read_history(history, check)
    config = read_config(path)
    policies = {release: k6(config, run["count"]) for release, run in runs.items()}
    policy = next(iter(policies.values()))
    require(policy.rules)
    found = [
        {
            "limit": rule.label(),
            "mutation": "remove" if looser is None else "double",
            "mutated_limit": None if looser is None or mutant is None else looser.label(),
            "result": "UNSUPPORTED" if mutant is None else "UNDETECTED",
            "detecting_runs": [],
            "exceeded_runs": [],
        }
        for rule, looser, mutant in mutations(policy)
    ]
    rows = []
    for release, observed, problem in measured_runs(runs, folder):
        original = None
        if observed is not None:
            values, bad = sorted(observed[0]), observed[1]
            original = verdict(policies[release], values, bad)
            for entry, (_, _, mutant) in zip(found, mutations(policies[release])):
                if entry["limit"] in original["violated"]:
                    entry["exceeded_runs"].append(release)
                if mutant is not None and verdict(mutant, values, bad)["decision"] != original["decision"]:
                    entry["result"] = "DETECTED"
                    entry["detecting_runs"].append(release)
        rows.append({"release": release, "original": original, "problem": problem})
    results = [entry["result"] for entry in found]
    if any(row["problem"] for row in rows):
        review = "INCOMPLETE"
    else:
        review = "GAPS_FOUND" if "UNDETECTED" in results else "ALL_DETECTED"
    return {
        "schema_version": 1,
        "engine": "k6",
        "review": review,
        "authorizes_deployment": False,
        "check": check,
        "totals": {name: results.count(name.upper()) for name in ("detected", "undetected", "unsupported")},
        "mutations": found,
        "runs": rows,
    }


def counted(result):
    totals = result["totals"]
    text = f"{totals['detected']} of {totals['detected'] + totals['undetected']} supported mutations detected"
    compared = sum(row["problem"] is None for row in result["runs"])
    return f"{text} by {compared} recorded run{'s'[: compared != 1]}, {totals['unsupported']} unsupported"


def why(entry):
    runs = ", ".join(entry["detecting_runs"] or entry["exceeded_runs"])
    if entry["result"] == "DETECTED":
        return f"PASS instead of BLOCK for {runs}"
    if entry["result"] == "UNSUPPORTED":
        return "there is no looser limit"
    return f"exceeded in {runs}, still blocked" if runs else "no run exceeds the limit"


def change(entry):
    if entry["mutation"] == "remove":
        return "removed"
    return "doubled" + (f" to {entry['mutated_limit']}" if entry["mutated_limit"] else "")


def show_mutations(result):
    print(f"{result['review']} | k6 | {counted(result)} | check {result['check']}\n")
    for row in result["runs"]:
        if row["problem"] is None:
            print(
                f"{row['release']} | {row['original']['decision']} | violated: "
                + (", ".join(row["original"]["violated"]) or "none")
            )
        else:
            print(f"{row['release']} | INVALID | {PROBLEMS[row['problem']]}")
    print()
    for entry in result["mutations"]:
        print(f"{entry['limit']} {change(entry)} | {entry['result']} | {why(entry)}")
    print(f"\n{HOW[result['review']]} {LIMITS}")


def markdown_mutations(result):
    """A summary for a CI job page, with one row for each mutation."""
    headline = result["review"].replace("_", " ").lower()
    rows = [[entry["limit"], change(entry), entry["result"].lower(), why(entry)] for entry in result["mutations"]]
    invalid = [f"- {code(row['release'])}: {PROBLEMS[row['problem']]}." for row in result["runs"] if row["problem"]]
    return "\n\n".join(
        [
            f"### Policy mutations: {headline}",
            f"{HOW[result['review']]} Check {code(result['check'])}: {counted(result)}.",
            markdown_table(["Limit", "Mutation", "Result", "Why"], rows),
            *(["\n".join(invalid)] if invalid else []),
            f"{LIMITS} This summary never approves a deployment.",
        ]
    )
