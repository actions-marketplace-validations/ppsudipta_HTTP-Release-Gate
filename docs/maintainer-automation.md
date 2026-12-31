# Maintainer automation

On main, open **Actions → Maintainer digest → Run workflow** or inspect the daily run around 01:57 IST. Scheduled starts can be delayed. Read the job summary and warnings. This report is public. It uses a read-only repository token and publishes no comment text. The queue job checks out only the trusted triage script from the main run revision.

* Inspect open PRs for conflicts, draft status and review decisions. UNKNOWN needs another check. Continue to inspect required CI, reviews and the current diff before merging.
* The last ordinary comment from someone other than the owner or Actions bot is a possible reply. Read the full conversation including inline reviews. Seven days without an update is a reminder for the maintainer to check in.
* The digest flags a latest `/assign`, `/claim` or `/unassign` for follow-up. Check current state and earlier comments before acting.
* Below ten unassigned issues the report emits a warning. Only the existing maintenance task evaluates the batch rule after assignments.
* External results cover public PRs updated in a rolling 72-hour window, including up to 50 recent approval reviews per PR. Results may repeat or be incomplete due to search indexing, token scope or search limits. Keep independent verification and notification history.
* Read queries retry twice on API errors. A failed job can be run again manually. No writes are retried. The separate 03:15 IST fallback still handles missed maintenance runs.

**Welcome first issue** posts one fixed greeting only for an unaffiliated human's first issue when it is still open, unlocked and unanswered. It skips reruns and prior issue or PR authors when returned by the issues API. It has issue write permission only. Disable either workflow independently from Actions.

## Handoff

Keep a full scan on the first maintenance run and at least weekly. Never give a coding assistant a repository token. Optional Copilot Free work includes drafting synthetic test fixtures, examples and spelling corrections. Review the diff and run the checks in CONTRIBUTING.md before accepting suggestions. Keep security, publishing, approvals and merges under maintainer control.

## Assignment confirmations

**Confirm issue assignments** handles new GitHub issue assignment events for human contributors other than the repository owner. It checks the current assignee and skips locked or closed issues. A hidden assignment-event ID in the bot comment prevents duplicate acknowledgements on reruns. A later reassignment gets a fresh message. The workflow never selects volunteers, approves PRs or merges code.

Assign through GitHub or the maintainer integration after checking earlier claims and linked work. Assignments made by another workflow with its default GITHUB_TOKEN generally do not trigger this workflow. If a confirmation is missing, check the Actions run and the thread before retrying. Keep technical answers separate from the acknowledgement.

## Self-service commands

**Issue commands** handles new exact commands and explicit self-assignment phrases on issues only. The job uses issue write and pull request read access without checking out code. It serializes commands by issue, checks the current comment and refuses changed state. It adds or removes only the commenter. An existing assignee cannot be displaced. The job confirms the result itself because GitHub suppresses follow-on assignment events from the default token.

Claims require a help wanted or good first issue label. Prior free text, competing claims, commit references, active PR mentions, directly linked PRs, restricted labels, #166 and threads reaching the 100-item comment or timeline limit go to regular maintainer review. The job logs its decision without quoting contributor input. It does not parse natural language. An unassigned volunteer can withdraw a pending request with `/unassign` even though there is no assignment to remove.

The final read and GitHub write are separate operations. Concurrent manual edits can still race. Inspect failed runs for changed assignments or missing comments. Reruns skip writes. Check the live thread before taking action. Disable **Issue commands** to pause self-service independently of manual assignment confirmations.

## Change queue and recovery

The daily digest includes a read-only **queue** job. Its logs store one `HRG_SNAPSHOT_V1` metadata record and a compact `HRG_QUEUE_V1` report. GitHub retains those observations under the repository log retention policy. A snapshot is not proof that a maintainer finished a task. The job selects a successful main snapshot from 48 hours to six days ago, allowing overlap between checks. No usable history means all open items are included. No external storage, writable branch, or personal token is required.

Use a recent successful report only when the baseline predates the last completed review. Check newer activity after the report's start time, include outstanding work and recheck live PR status before acting. Fall back to a full scan on a coverage gap, missing logs, invalid data or uncertain state. Retain regular full reviews for old questions. Changed issues, closed items, new PR revisions, review thread activity and CI rollups affect the queue. Draft, conflict, failed CI and owner flags prioritize review. They never authorize merging. Path matching is advisory, not an exhaustive security check. An incomplete thread list needs a full PR review. Always verify required checks on the exact live revision.

## Contributor help

The **Contributor help** workflow answers the seven commands in CONTRIBUTING.md on open issues only. It never runs contributor code. At 01:17 IST it checks up to five eligible reminders per day, once per assignment after seven quiet days. It skips shared, locked, blocked, deferred or sensitive work, owner and bot assignments, long discussions, visible PR work, and outstanding questions ending in a question mark from the current assignee. It never closes or reassigns issues. Disable this workflow to pause both features. Missed or edited commands can be posted as a fresh comment.

## Reviewed merges

At 01:57 IST daily, a separate scheduled workflow checks open PRs oldest first.
It merges at most one per run so the next decision uses a fresh base.
The owner must review the full change and approve the current head. Reserve approval
for in-scope work with no outstanding concerns. Keep security, permission,
dependency, publishing, deployment and incompatible changes for manual handling.
The path filter is an additional safeguard and cannot classify all code changes.

The PR must include current main, have clean merge status, no outstanding review
requests or unresolved threads, a successful status rollup and successful
loopback-tests, kubernetes-gate, pr-summary and portable-cli jobs.
Large or incomplete responses are held for review. The job reads metadata only
and sends the reviewed head SHA to the merge API. Branch protections still apply.
A merge using GITHUB_TOKEN may not trigger downstream push workflows.
No issues are created by this job. The maintainer digest remains read-only.
