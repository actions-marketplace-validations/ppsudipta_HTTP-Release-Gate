# Maintainer automation

On main, open **Actions → Maintainer digest → Run workflow** or inspect the daily run around 01:57 IST. Scheduled starts can be delayed. Read the job summary and warnings. This report is public. It uses the repository token, checks out no code and publishes no comment text.

* Inspect open PRs for conflicts, draft status and review decisions. UNKNOWN needs another check. Continue to inspect required CI, reviews and the current diff before merging.
* The last ordinary comment from someone other than the owner or Actions bot is a possible reply. Read the full conversation including inline reviews. Seven days without an update is a reminder for the maintainer to check in.
* The digest flags a latest `/assign`, `/claim` or `/unassign` for follow-up. Check current state and earlier comments before acting.
* Below ten unassigned issues the report emits a warning. Only the existing maintenance task evaluates the batch rule after assignments.
* External results cover public PRs updated in a rolling 72-hour window, including up to 50 recent approval reviews per PR. Results may repeat or be incomplete due to search indexing, token scope or search limits. Keep independent verification and notification history.
* Read queries retry twice on API errors. A failed job can be run again manually. No writes are retried. The separate 03:15 IST fallback still handles missed maintenance runs.

**Welcome first issue** posts one fixed greeting only for an unaffiliated human's first issue when it is still open, unlocked and unanswered. It skips reruns and prior issue or PR authors when returned by the issues API. It has issue write permission only. Disable either workflow independently from Actions.

## Handoff

Keep the existing scheduler until a real digest has been compared with GitHub and a qualifying welcome has been observed. Never give a coding assistant a repository token. Optional Copilot Free work includes drafting synthetic test fixtures, examples and spelling corrections. Review the diff and run the checks in CONTRIBUTING.md before accepting suggestions. Keep security, publishing, approvals and merges under maintainer control.

## Assignment confirmations

**Confirm issue assignments** handles new GitHub issue assignment events for human contributors other than the repository owner. It checks the current assignee and skips locked or closed issues. A hidden assignment-event ID in the bot comment prevents duplicate acknowledgements on reruns. A later reassignment gets a fresh message. The workflow never selects volunteers, approves PRs or merges code.

Assign through GitHub or the maintainer integration after checking earlier claims and linked work. Assignments made by another workflow with its default GITHUB_TOKEN generally do not trigger this workflow. If a confirmation is missing, check the Actions run and the thread before retrying. Keep technical answers separate from the acknowledgement.

## Self-service commands

**Issue commands** handles new exact commands on issues only. The job uses issue write and pull request read access without checking out code. It serializes commands by issue, checks the current comment and refuses changed state. It adds or removes only the commenter. An existing assignee cannot be displaced. The job confirms the result itself because GitHub suppresses follow-on assignment events from the default token.

Claims require a help wanted or good first issue label. Prior free text, competing claims, commit references, active PR mentions, directly linked PRs, restricted labels, #166 and threads reaching the 100-item comment or timeline limit go to regular maintainer review. The job logs its decision without quoting contributor input. It does not parse natural language. An unassigned volunteer can withdraw a pending request with `/unassign` even though there is no assignment to remove.

The final read and GitHub write are separate operations. Concurrent manual edits can still race. Inspect failed runs for changed assignments or missing comments. Reruns skip writes. Check the live thread before taking action. Disable **Issue commands** to pause self-service independently of manual assignment confirmations.
