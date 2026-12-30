"""Compare what a native policy configures with an inventory of what a team expects. No measurement is involved."""

import re

from http_release_gate.report import markdown_table
from http_release_gate.review import NAME, code, require

MAX_ENDPOINTS, MAX_REQUIREMENTS = 100, 20
# What meets a requirement: the setting of that name, written in the policy, or one of these.
SETTINGS = {
    name: {name}
    for name in (
        "expect-status",
        "expect-content-type",
        "require-header",
        "require-key",
        "expect-json",
        "expect-type",
        "min-items",
        "max-items",
        "max-p95-ms",
        "max-p99-ms",
    )
} | {"error-budget": {"min-pct", "max-error-pct"}}
LIMITS = "A configured check is no proof that it detects a bad release, or that the inventory is complete."


def read_inventory(path):
    """The names of the requirements of each expected endpoint."""
    from http_release_gate.suite import read_yaml

    data = read_yaml(str(path))
    require(type(data) is dict and set(data) == {"version", "endpoints"})
    require(type(data["version"]) is int and data["version"] == 1)
    require(type(data["endpoints"]) is list and 1 <= len(data["endpoints"]) <= MAX_ENDPOINTS)
    inventory = {}
    for entry in data["endpoints"]:
        require(type(entry) is dict and set(entry) == {"id", "requires"})
        name, wanted = entry["id"], entry["requires"]
        require(type(name) is str and re.fullmatch(NAME, name) and name not in inventory)
        require(type(wanted) is list and 1 <= len(wanted) <= MAX_REQUIREMENTS)
        require(all(type(item) is str and re.fullmatch(NAME, item) for item in wanted))
        require(len(set(wanted)) == len(wanted))
        inventory[name] = wanted
    return inventory


def coverage(inventory, policy):
    """What the policy writes down of each entry. A default that the live check would use is not counted."""
    from http_release_gate.suite import parse_policy, read_yaml

    expected, data = read_inventory(inventory), read_yaml(str(policy))
    parse_policy(data)
    entries = []
    for name, wanted in expected.items():
        rows = [row for row in data["endpoints"] if row.get("name") == name]
        written = set(rows[0]) if len(rows) == 1 else set()
        requirements = [
            {
                "name": item,
                "result": "UNSUPPORTED"
                if item not in SETTINGS
                else "COVERED"
                if SETTINGS[item] & written
                else "MISSING",
            }
            for item in wanted
        ]
        covered = sum(item["result"] == "COVERED" for item in requirements)
        status = "COVERED" if covered == len(wanted) else "PARTIAL" if rows else "MISSING"
        entries.append({"id": name, "status": "AMBIGUOUS" if len(rows) > 1 else status, "requirements": requirements})
    results = [item["result"] for entry in entries for item in entry["requirements"]]
    totals = {name: results.count(name.upper()) for name in ("covered", "missing", "unsupported")}
    names = [row.get("name") for row in data["endpoints"]]
    return {
        "schema_version": 1,
        "review": "COVERED" if totals["covered"] == len(results) else "GAPS_FOUND",
        "authorizes_deployment": False,
        "totals": {"required": len(results)} | totals,
        "endpoints": entries,
        "extra": {
            "named": sorted({name for name in names if name is not None and name not in expected}),
            "unnamed": names.count(None),
        },
    }


def counted(totals):
    return (
        f"{totals['covered']} of {totals['required']} required checks configured, "
        f"{totals['missing']} missing, {totals['unsupported']} unsupported"
    )


STATUS = {
    "COVERED": "every required check is configured",
    "PARTIAL": "the policy has the endpoint, but not every required check",
    "MISSING": "the policy has no endpoint with this name",
    "AMBIGUOUS": "the policy has several endpoints with this name",
}


def extras(result, style=str):
    names = [style(name) for name in result["extra"]["named"]]
    if result["extra"]["unnamed"]:
        names.append(f"{result['extra']['unnamed']} without a name")
    return ", ".join(names) or "none"


def show_coverage(result):
    print(f"{result['review']} | {counted(result['totals'])}\n")
    for entry in result["endpoints"]:
        print(f"{entry['id']} | {entry['status']} | {STATUS[entry['status']]}")
        for item in entry["requirements"]:
            print(f"  {item['result']:11} {item['name']}")
    print(f"\nEndpoints that the inventory does not have: {extras(result)}.")
    print(LIMITS)


def markdown_coverage(result):
    """A summary for a CI job page, with one row for each entry of the inventory."""
    rows = []
    for entry in result["endpoints"]:
        lists = [
            ", ".join(item["name"] for item in entry["requirements"] if item["result"] == name)
            for name in ("COVERED", "MISSING", "UNSUPPORTED")
        ]
        rows.append([code(entry["id"]), entry["status"].lower(), *lists])
    return "\n\n".join(
        [
            f"### Policy coverage: {result['review'].replace('_', ' ').lower()}",
            f"{counted(result['totals'])}.",
            markdown_table(["Endpoint", "Status", "Configured", "Missing", "Unsupported"], rows),
            f"Endpoints that the inventory does not have: {extras(result, code)}.",
            f"{LIMITS} This summary never approves a deployment.",
        ]
    )
