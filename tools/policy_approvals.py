"""Report which findings of a changed gate.yml the reviewers of a pull request approved or rejected (#172).

Run it from a trusted workflow of the default branch, as examples/github-policy-approvals.yml does, with
GITHUB_REPOSITORY, GITHUB_TOKEN and PULL_REQUEST in the environment. It reads the pull request, both policies and
the list of reviewers through GitHub's API, never from a checkout, and prints Markdown. The rules are in
finding_decisions.py. Exit 0 means that the state was worked out, whatever it is; exit 2 that there is none.
"""

import json
import os
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

from http_release_gate.suite import read_yaml
from tools.finding_decisions import MAX_COMMENTS, MAX_POLICY, decide, require

POLICY, REVIEWERS = "gate.yml", ".github/policy-reviewers.yml"
PULL = """query($owner: String!, $name: String!, $number: Int!) { repository(owner: $owner, name: $name) {
  databaseId defaultBranchRef { name target { oid } }
  pullRequest(number: $number) { state baseRefName headRefOid
    author { ... on User { databaseId } ... on Bot { databaseId } } } } }"""
FILE = """query($owner: String!, $name: String!, $file: String!) { repository(owner: $owner, name: $name) {
  object(expression: $file) { ... on Blob { byteSize isBinary isTruncated text } } } }"""
PAGE = """query($owner: String!, $name: String!, $number: Int!, $after: String) {
  repository(owner: $owner, name: $name) { pullRequest(number: $number) { headRefOid
    page: NODES { totalCount pageInfo { hasNextPage endCursor } nodes { FIELDS } } } } }"""
COMMITS = PAGE.replace("NODES", "commits(first: 100, after: $after)").replace(
    "FIELDS", "commit { oid author { user { databaseId } } committer { user { databaseId } } }"
)
# The ID of a comment no longer fits the 32 bits of `databaseId`.
COMMENTS = PAGE.replace("NODES", "comments(first: 100, after: $after)").replace(
    "FIELDS",
    "fullDatabaseId lastEditedAt body author { __typename ... on User { databaseId } ... on Bot { databaseId } }",
)


def ask(query, **variables):
    """One request to the GraphQL API. A partial answer has `errors` and counts as none."""
    owner, name = os.environ["GITHUB_REPOSITORY"].split("/")
    request = urllib.request.Request(
        os.environ.get("GITHUB_GRAPHQL_URL", "https://api.github.com/graphql"),
        json.dumps({"query": query, "variables": {"owner": owner, "name": name, **variables}}).encode(),
        {"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        answer = json.load(response)
    require("errors" not in answer, "GitHub's API gave an error")
    return answer["data"]["repository"]


def pages(query, number, head, limit):
    """Every node of a connection, all read at the same head commit."""
    found, after = [], None
    while True:
        pull = ask(query, number=number, after=after)["pullRequest"]
        require(pull["headRefOid"] == head, "the pull request got a new commit while it was read")
        page = pull["page"]
        found += page["nodes"]
        require(page["totalCount"] <= limit, f"more than {limit} commits or comments")
        if not page["pageInfo"]["hasNextPage"]:
            require(len(found) == page["totalCount"], "the commits or comments changed while they were read")
            return found
        after = page["pageInfo"]["endCursor"]


def content(commit, path):
    """The bytes of a file at a commit, read as data."""
    blob = ask(FILE, file=f"{commit}:{path}")["object"]
    require(blob and blob.get("text") is not None, f"no text file {path} in the commit")
    require(not blob["isBinary"] and not blob["isTruncated"], f"{path} is not complete")
    require(blob["byteSize"] <= MAX_POLICY, f"{path} has more than {MAX_POLICY} bytes")
    return blob["text"].encode()


def account(actor):
    return actor and actor.get("databaseId")


def review(base, proposed):
    """The report of `review gate` on two policies. Its bytes are a part of each finding's ID, so names are fixed."""
    with tempfile.TemporaryDirectory() as work:
        for name, policy in (("base.yml", base), ("proposed.yml", proposed)):
            Path(work, name).write_bytes(policy)
        command = [sys.executable, "-m", "http_release_gate.cli", "review", "gate"]
        run = subprocess.run(
            [*command, *(str(Path(work, name)) for name in ("base.yml", "proposed.yml")), "--format", "json-v1"],
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=120,
        )
    require(run.returncode in (0, 1), "the policies cannot be compared")
    return run.stdout


def reviewers(raw):
    with tempfile.TemporaryDirectory() as work:
        Path(work, "reviewers.yml").write_bytes(raw)
        listed = read_yaml(Path(work, "reviewers.yml"))
    require(type(listed) is dict and set(listed) == {"reviewers"}, "the list of reviewers needs the key reviewers")
    require(type(listed["reviewers"]) is list and listed["reviewers"], "the list of reviewers is empty")
    return listed["reviewers"]


def collect(number):
    """The state of every finding of one pull request, from GitHub's API."""
    repository = ask(PULL, number=number)
    pull, default = repository["pullRequest"], repository["defaultBranchRef"]
    require(pull["state"] == "OPEN", "the pull request is not open")
    require(pull["baseRefName"] == default["name"], "the pull request does not go into the default branch")
    head, tip = pull["headRefOid"], default["target"]["oid"]
    base = content(tip, POLICY)
    commits = [node["commit"] for node in pages(COMMITS, number, head, 10000)]
    comments = pages(COMMENTS, number, head, MAX_COMMENTS)
    return decide(
        repository["databaseId"],
        {"number": number, "head_sha": head, "author_id": account(pull["author"])},
        [
            {"sha": commit["oid"]}
            | {f"{who}_id": account(commit[who] and commit[who]["user"]) for who in ("author", "committer")}
            for commit in commits
        ],
        base,
        review(base, content(head, POLICY)),
        reviewers(content(tip, REVIEWERS)),
        [
            {
                "id": int(comment["fullDatabaseId"]),
                "author_id": account(comment["author"]),
                "author_type": comment["author"] and comment["author"]["__typename"],
                "last_edited_at": comment["lastEditedAt"],
                "body": comment["body"],
            }
            for comment in comments
        ],
    )


def value(limit):
    return "-" if limit is None else ", ".join(map(str, limit)) if isinstance(limit, list) else str(limit)


def markdown(result):
    """IDs, positions, names of rules, limits, states and user IDs. No route, name of an endpoint or comment."""
    lines = [f"### Policy decisions: {result['result'].replace('_', ' ').lower()}", ""]
    lines += [f"For commit {result['head_sha']}.", ""]
    if result["findings"]:
        lines.append("| Finding | Endpoint | Rule | Base | Proposed | State | Approved by | Rejected by |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
        for finding in result["findings"]:
            sides = [str(finding[side] or "-") for side in ("base_position", "proposed_position")]
            people = [", ".join(map(str, finding[who])) or "-" for who in ("approved_by", "rejected_by")]
            rule = f"{finding['check'] or 'endpoint'}: {finding['result'].replace('_', ' ').lower()}"
            limits = [value(finding["base"]), value(finding["proposed"])]
            cells = [f"`{finding['id']}`", " → ".join(sides), rule, *limits, finding["state"], *people]
            lines.append(f"| {' | '.join(cells)} |")
        lines += ["", "To decide, a reviewer writes a comment whose first line is `/policy approve ID`,"]
        lines += ["`/policy reject ID` or `/policy revoke ID`. A new commit asks again.", ""]
    ignored = [f"{count} {reason.replace('_', ' ')}" for reason, count in result["ignored"].items() if count]
    if ignored:
        lines += [f"Ignored commands: {', '.join(ignored)}.", ""]
    return "\n".join([*lines, "This approves no deployment."])


def main():
    try:
        result = collect(int(os.environ["PULL_REQUEST"]))
    except (ValueError, KeyError, TypeError, OSError, RecursionError, subprocess.SubprocessError) as problem:
        # Only our own messages: another one can quote a policy or an answer of the API.
        reason = str(problem) if type(problem) is ValueError else type(problem).__name__
        print(f"No state: {reason}", file=sys.stderr)
        return 2
    print(markdown(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
