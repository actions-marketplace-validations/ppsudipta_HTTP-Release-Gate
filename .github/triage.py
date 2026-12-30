"""Read only public repository metadata. Never print discussion text or file names."""
import datetime as dt
import json
import os
import subprocess
import time

ROOT = "repos/ppsudipta/HTTP-Release-Gate/"
PREFIX = "HRG_SNAPSHOT_V1 "
QUERY = """query($cursor:String) {
  repository(owner:"ppsudipta",name:"HTTP-Release-Gate") {
    KIND(states:OPEN,first:20,after:$cursor,orderBy:{field:CREATED_AT,direction:ASC}) {
      totalCount pageInfo { hasNextPage endCursor }
      nodes {
        number updatedAt comments(last:1) { totalCount nodes { updatedAt } }
        EXTRA
      }
    }
  }
}"""
PULL = """
isDraft mergeable reviewDecision headRefOid baseRefOid baseRefName
commits(last:1) { nodes { commit { statusCheckRollup { state } } } }
reviews(last:1) { totalCount nodes { updatedAt state } }
reviewThreads(first:50) { totalCount nodes { isResolved comments(last:1) { totalCount nodes { updatedAt } } } }
files(first:100) { totalCount nodes { path } }
"""


def get(path, fields=None, raw=False):
    args = ["gh", "api", path]
    if fields:
        args += ["--input", "-"]
    for delay in (0, 3, 10):
        time.sleep(delay)
        result = subprocess.run(args, input=json.dumps(fields) if fields else None,
                                text=True, capture_output=True, timeout=45, check=False)
        if result.returncode == 0:
            if raw:
                return result.stdout
            data = json.loads(result.stdout)
            if not data.get("errors"):
                return data
    raise RuntimeError("Incomplete GitHub response")


def collect(kind):
    query = QUERY.replace("KIND", kind).replace("EXTRA", PULL if kind == "pullRequests" else
                                              "assignees(first:1) { totalCount }")
    cursor = None
    items = {}
    while True:
        page = get("graphql", {"query": query, "variables": {"cursor": cursor}})["data"]["repository"][kind]
        for item in page["nodes"]:
            items[str(item["number"])] = item
        if not page["pageInfo"]["hasNextPage"]:
            if len(items) != page["totalCount"]:
                raise RuntimeError("Open set changed during pagination")
            return items
        cursor = page["pageInfo"]["endCursor"]


def conversation(connection):
    return [connection["totalCount"], *[n["updatedAt"] for n in connection["nodes"]]]


def classify(item):
    flags = []
    files = item["files"]
    paths = [f["path"].lower() for f in files["nodes"]]
    if item["isDraft"]:
        flags.append("draft")
    if item["mergeable"] != "MERGEABLE":
        flags.append(item["mergeable"])
    reviews = item["reviewDecision"]
    if reviews and reviews != "APPROVED":
        flags.append(reviews)
    threads = item["reviewThreads"]
    if threads["totalCount"] > len(threads["nodes"]):
        flags.append("incomplete")
    if any(not t["isResolved"] for t in threads["nodes"]):
        flags.append("unresolved")
    if files["totalCount"] != len(paths) or item["baseRefName"] != "main" or any(
        p.startswith((".github/", "deploy/", "docker", "k8s/", "infra/", "tools/"))
        or any(term in p for term in ("security", "auth", "secret", "permission", "requirements",
                                      "pyproject", "lockfile", ".lock", "publish", "action.yml", "release.yml"))
        for p in paths
    ):
        flags.append("owner")
    rollup = item["commits"]["nodes"][-1]["commit"]["statusCheckRollup"] or {}
    state = rollup.get("state", "UNKNOWN")
    if state != "SUCCESS":
        flags.append("CI_" + state)
    return {"head": item["headRefOid"], "base": item["baseRefOid"], "flags": flags,
            "reviews": conversation(item["reviews"]), "decision": reviews,
            "threads": [[t["isResolved"], *conversation(t["comments"])] for t in threads["nodes"]]}


def snapshot(start):
    data = {"start": start, "run": int(os.environ["GITHUB_RUN_ID"]), "issues": {}, "prs": {}}
    for number, item in collect("issues").items():
        data["issues"][number] = [item["updatedAt"], item["assignees"]["totalCount"],
                                  *conversation(item["comments"])]
    for number, item in collect("pullRequests").items():
        data["prs"][number] = {**classify(item), "updated": item["updatedAt"],
                               "comments": conversation(item["comments"])}
    return data


def previous(now):
    # Use an older observation than the 48-hour maintenance interval, with overlap.
    runs = get(ROOT + "actions/workflows/maintainer-digest.yml/runs?branch=main&status=success&per_page=40")
    for run in runs["workflow_runs"]:
        if run["event"] not in ("schedule", "workflow_dispatch") or run["head_branch"] != "main":
            continue
        age = now - dt.datetime.fromisoformat(run["created_at"].replace("Z", "+00:00"))
        if not dt.timedelta(hours=48) <= age <= dt.timedelta(days=6):
            continue
        jobs = get(ROOT + f"actions/runs/{run['id']}/jobs")["jobs"]
        for job in jobs:
            if job["name"] != "queue" or job["conclusion"] != "success":
                continue
            log = get(ROOT + f"actions/jobs/{job['id']}/logs", raw=True)
            rows = [line.split(PREFIX, 1)[1] for line in log.splitlines() if PREFIX in line]
            if len(rows) == 1:
                saved = json.loads(rows[0])
                if saved["run"] == run["id"] and "issues" in saved and "prs" in saved:
                    return saved
    return None


def delta(current, old):
    result = {"run": current["run"], "start": current["start"], "since": old["start"] if old else None,
              "baseline": old["run"] if old else None,
              "unassigned": sum(i[1] == 0 for i in current["issues"].values()), "issues": [], "prs": {}}
    for key, value in current["issues"].items():
        if not old or old["issues"].get(key) != value:
            result["issues"].append(int(key))
    for key, pr in current["prs"].items():
        changed = not old or old["prs"].get(key) != pr
        # Always retain ready items and uncertain/unfinished checks for reassessment.
        result["prs"][key] = {"changed": changed, "flags": pr["flags"]}
    for kind in ("issues", "prs"):
        result["gone_" + kind] = sorted(set(old[kind]) - set(current[kind])) if old else []
    return result


def main():
    now = dt.datetime.now(dt.timezone.utc)
    current = snapshot(now.isoformat())
    try:
        old = previous(now)
    except (RuntimeError, KeyError, ValueError, subprocess.TimeoutExpired):
        old = None
    report = delta(current, old)
    print(PREFIX + json.dumps(current, separators=(",", ":")))
    print("HRG_QUEUE_V1 " + json.dumps(report, separators=(",", ":")))
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
        print("## Maintenance queue", file=summary)
        print("Changes since " + report["since"] if old else "No reliable baseline. Full review needed.", file=summary)
        print("\nIssues to check:", ", ".join(f"#{n}" for n in report["issues"]) or "none", file=summary)
        for number, status in report["prs"].items():
            print(f"- PR #{number} — " + (", ".join(status["flags"]) or "review candidate"), file=summary)


if __name__ == "__main__":
    main()
