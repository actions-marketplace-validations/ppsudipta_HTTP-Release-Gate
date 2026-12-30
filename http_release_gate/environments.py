"""Compare the native policies of several environments. Nothing is requested or measured."""

import re

from http_release_gate.report import markdown_table
from http_release_gate.review import NAME, code, require

MAX_ENVIRONMENTS, MAX_DIFFERENCES, MAX_REASON = 10, 200, 200
# The checks in the order of a report, each with the settings of a policy that write it down.
CHECKS = {
    "route": {"route"},
    "expect-status": {"expect-status"},
    "error-budget": {"min-pct", "max-error-pct"},
    "samples": {"samples"},
    "timeout-ms": {"timeout-ms"},
    "max-p95-ms": {"max-p95-ms"},
    "max-p99-ms": {"max-p99-ms"},
    "expect-content-type": {"expect-content-type"},
    "require-header": {"require-header"},
    "require-key": {"require-key"},
    "expect-type": {"expect-type"},
    "min-items": {"min-items"},
    "max-items": {"max-items"},
    "expect-json": {"expect-json"},
}
ON_A_KEY = {"expect-type", "min-items", "max-items", "expect-json"}  # They say something about the `require-key` only.
STRICTER = dict.fromkeys(("error-budget", "timeout-ms", "max-p95-ms", "max-p99-ms", "max-items"), min) | {"min-items": max}
SHOWN = {*STRICTER, "samples", "expect-status"}  # The values of the others can be private, so a report only groups them.
RESULTS = ("SAME", "DIFFERENT", "MISSING", "INCOMPATIBLE")
LIMITS = "Nothing says which value is right for an environment, and nothing was measured."


def effective(endpoint):
    """What a live check applies for each of CHECKS, in a form that compares equal when it means the same."""
    value = endpoint.expected[0] if endpoint.expected else None
    header, budget = endpoint.required_header, endpoint.max_error_bps
    return {
        "route": endpoint.route,
        "expect-status": tuple(sorted(set(endpoint.expected_statuses))),
        "error-budget": (100 - endpoint.minimum) * 100 if budget is None else budget,
        "samples": endpoint.samples,
        "timeout-ms": endpoint.timeout,
        "max-p95-ms": endpoint.budget,
        "max-p99-ms": endpoint.max_p99_ms,
        "expect-content-type": endpoint.content_type,
        "require-header": header and header.lower(),
        "require-key": endpoint.key,
        "expect-type": endpoint.expected_type,
        "min-items": endpoint.min_items,
        "max-items": endpoint.max_items,
        "expect-json": (type(value).__name__, value) if endpoint.expected else None,
    }


def read_profile(path):
    """The endpoints of one policy by name: the value of each check, and the checks that the policy writes down."""
    from http_release_gate.suite import parse_policy, read_yaml

    data = read_yaml(str(path))
    profile = {}
    for row, endpoint in zip(data["endpoints"], parse_policy(data)[1]):
        name = endpoint.name
        require(name is not None and re.fullmatch(NAME, name) and name not in profile)
        written = {*row, *(data.keys() & {"timeout-ms"})}
        profile[name] = effective(endpoint), {check for check, names in CHECKS.items() if names & written}
    return profile


def pinned(check, value):
    """The value of an entry, read by the parser of a policy. Null stands for a check that is absent."""
    from http_release_gate.suite import parse_endpoint

    if check == "endpoint":
        require(value in ("present", None))
        return value
    require(check in CHECKS)
    if value is None:
        return None
    row = {"route": "/"} | ({"require-key": "any"} if check in ON_A_KEY else {})
    return effective(parse_endpoint(row | {"max-error-pct" if check == "error-budget" else check: value}, 1))[check]


def read_differences(path):
    """The number and the value of each entry, by endpoint, check and environment."""
    from http_release_gate.suite import read_yaml

    data = read_yaml(str(path))
    require(type(data) is dict and set(data) == {"version", "differences"})
    require(type(data["version"]) is int and data["version"] == 1)
    require(type(data["differences"]) is list and len(data["differences"]) <= MAX_DIFFERENCES)
    entries = {}
    for entry in data["differences"]:
        require(type(entry) is dict and set(entry) == {"id", "check", "environment", "value", "reason"})
        *key, reason = (entry[name] for name in ("id", "check", "environment", "reason"))
        require(all(type(item) is str and re.fullmatch(NAME, item) for item in key) and tuple(key) not in entries)
        require(type(reason) is str and reason.strip() and len(reason) <= MAX_REASON)
        entries[tuple(key)] = len(entries) + 1, pinned(entry["check"], entry["value"])
    return entries


def select(arguments):
    """The files of NAME=FILE arguments, in the order given."""
    files = {}
    for argument in arguments:
        name, _, file = str(argument).partition("=")
        require(re.fullmatch(NAME, name) and file and name not in files)
        files[name] = file
    require(2 <= len(files) <= MAX_ENVIRONMENTS)
    return files


def strictest(check, values):
    """The environments with the strictest of these comparable limits. None are named where there is no strict side."""
    if check in STRICTER:
        best = STRICTER[check](values.values())
    elif check == "expect-status":
        best = next((v for v in values.values() if all(set(v) <= set(other) for other in values.values())), None)
    else:
        return []
    return [name for name, value in values.items() if value == best]


def shown(check, value):
    """The value of a check as a report has it. None where it can be private or the check is absent."""
    if value is None or check not in SHOWN:
        return None
    if check == "error-budget":
        return value // 100 if value % 100 == 0 else value / 100
    return value


def weakened(base, proposed):
    """The checks of one endpoint that `proposed` does not apply as strictly as `base`, each judged by itself."""
    same_key, rows = base["require-key"] == proposed["require-key"], []
    for check in CHECKS:
        old, new = base[check], proposed[check]
        comparable = check not in ON_A_KEY or same_key
        if old is None or (comparable and old == new):
            continue
        best = strictest(check, {"base": old, "proposed": new}) if comparable and new is not None else []
        if comparable and check == "expect-type" and {old, new} == {"integer", "number"}:
            best = ["base" if old == "integer" else "proposed"]  # Each integer is a number.
        if "proposed" not in best:
            result = "REMOVED" if new is None else "LOOSER" if best else "NOT_COMPARABLE"
            rows.append({"check": check, "result": result, "base": shown(check, old), "proposed": shown(check, new)})
    return rows


def judge(check, values, keys):
    """One check across the environments that have its endpoint. A value is None where the check is absent."""
    present = {name: value for name, value in values.items() if value is not None}
    comparable = check not in ON_A_KEY or len({keys[name] for name in present}) == 1
    if len(present) < len(values):
        result = "MISSING"
    elif not comparable:
        result = "INCOMPATIBLE"
    else:
        result = "SAME" if len(set(values.values())) == 1 else "DIFFERENT"
    return result, strictest(check, present) if comparable and result != "SAME" else []


def compare(arguments, differences=None):
    files = select(arguments)
    profiles = {name: read_profile(file) for name, file in files.items()}
    entries, used = {} if differences is None else read_differences(differences), set()

    def finding(endpoint, check, values, keys, written):
        result, best = judge(check, values, keys)
        # Values that agree are in one group. A count of items means nothing without the key that it counts.
        same = {
            name: None if value is None else (value, keys[name] if check in ON_A_KEY else None)
            for name, value in values.items()
        }
        numbers = {value: i for i, value in enumerate(dict.fromkeys(v for v in same.values() if v is not None), 1)}
        found = {}
        for name, value in values.items():
            number, expected = entries.get((endpoint, check, name), (None, None))
            if result != "SAME" and number and expected == value:
                found[name] = number
        used.update(found.values())
        cells = []
        for name in files:
            value = values.get(name)
            if name not in values or (check == "endpoint" and value is None):
                state = "NO_ENDPOINT"
            else:
                state = "ABSENT" if value is None else "SET" if name in written else "DEFAULT"
            cells.append(
                {
                    "environment": name,
                    "state": state,
                    "value": shown(check, value),
                    "group": numbers.get(same.get(name)),
                }
            )
        return {
            "check": check,
            "result": result,
            "documented": result != "SAME" and len({same[name] for name in values if name not in found}) <= 1,
            "entries": sorted(found.values()),
            "strictest": best,
            "values": cells,
        }

    endpoints = []
    for endpoint in sorted(set().union(*profiles.values())):
        have = {name: profile[endpoint] for name, profile in profiles.items() if endpoint in profile}
        keys, rows = {name: values["require-key"] for name, (values, _) in have.items()}, []
        if len(have) < len(files):
            there = {name: "present" if name in have else None for name in files}
            rows.append(finding(endpoint, "endpoint", there, keys, have))
        for check in CHECKS if len(have) > 1 else ():
            written = {name for name, (_, names) in have.items() if check in names}
            if written:
                values = {name: values[check] for name, (values, _) in have.items()}
                rows.append(finding(endpoint, check, values, keys, written))
        endpoints.append({"id": endpoint, "checks": rows})
    rows = [row for entry in endpoints for row in entry["checks"]]
    totals = {result.lower(): sum(row["result"] == result for row in rows) for result in RESULTS}
    documented = sum(row["documented"] for row in rows)
    return {
        "schema_version": 1,
        "review": "NO_OPEN_DIFFERENCES" if totals["same"] + documented == len(rows) else "OPEN_DIFFERENCES",
        "authorizes_deployment": False,
        "environments": list(files),
        "totals": {"checks": len(rows)} | totals | {"documented": documented},
        "endpoints": endpoints,
        "unused_entries": sorted(number for number, _ in entries.values() if number not in used),
    }


def counted(result):
    totals = result["totals"]
    open_ones = totals["checks"] - totals["same"] - totals["documented"]
    return (
        f"{totals['checks']} checks in {len(result['environments'])} environments: {totals['same']} same, "
        f"{totals['different']} different, {totals['missing']} missing, {totals['incompatible']} incompatible | "
        f"{totals['documented']} documented, {open_ones} open"
    )


def cell(check, entry):
    if entry["state"] in ("ABSENT", "NO_ENDPOINT"):
        return entry["state"].replace("_", " ").lower()
    if check == "endpoint":
        return "present"
    value = entry["value"]
    if value is None:
        text = f"value {entry['group']}"
    elif check == "expect-status":
        text = ", ".join(map(str, value))
    else:
        text = f"{value}%" if check == "error-budget" else str(value)
    return text + (" (default)" if entry["state"] == "DEFAULT" else "")


def cells(row):
    """The result, the value of each environment and the strictest ones."""
    noted = f", documented ({', '.join(map(str, row['entries']))})" if row["documented"] else ""
    values = [cell(row["check"], entry) for entry in row["values"]]
    return [row["result"].lower() + noted, *values, ", ".join(row["strictest"]) or "-"]


def unused(result):
    if not result["unused_entries"]:
        return []
    numbers = ", ".join(map(str, result["unused_entries"]))
    return [f"Entries of the list of differences that match nothing: {numbers}."]


def show_environments(result):
    print(f"{result['review']} | {counted(result)}")
    for entry in result["endpoints"]:
        table = [["check", "result", *result["environments"], "strictest"]]
        table += [[row["check"], *cells(row)] for row in entry["checks"]]
        widths = [max(map(len, column)) for column in zip(*table)]
        print(f"\n{entry['id']}")
        for line in table:
            print("  " + "  ".join(text.ljust(width) for text, width in zip(line, widths)).rstrip())
    print()
    for text in [*unused(result), LIMITS]:
        print(text)


def markdown_environments(result):
    """A summary for a CI job page, with a row for each check that is not the same everywhere."""
    parts = [f"### Policy environments: {result['review'].replace('_', ' ').lower()}", f"{counted(result)}."]
    rows = [
        [code(entry["id"]), row["check"], *cells(row)]
        for entry in result["endpoints"]
        for row in entry["checks"]
        if row["result"] != "SAME"
    ]
    if rows:
        names = map(code, result["environments"])
        parts.append(markdown_table(["Endpoint", "Check", "Result", *names, "Strictest"], rows))
    return "\n\n".join([*parts, *unused(result), f"{LIMITS} This summary never approves a promotion or a deployment."])
