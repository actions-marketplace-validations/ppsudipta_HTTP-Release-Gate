# Proposal: decisions on single policy findings (#172)

Status: all three steps are done: the list of weakened rules, the deciding function `tools/finding_decisions.py`, and the [example workflow](../../examples/github-policy-approvals.yml) with `tools/policy_approvals.py`. The [guide](../policy-review.md#decide-on-single-findings-in-a-pull-request) has the setup. Nothing here authorizes a deployment.

## Use case and scope

A pull request weakens `gate.yml` on purpose. Today a reviewer approves the whole pull request, and nothing says that they saw the p99 limit go. With this integration they accept or reject each weakened rule by its ID, and a new commit asks again.

The first version covers one GitHub repository, native policies (`gate.yml`), pull requests into the default branch and a list of trusted reviewers. It reports the state of each finding. Not in it: the required check (#174), a stored history (#173), teams and quorum (#175), exceptions (#161) and k6 policies.

## What one finding is

The versioned report has one entry in `findings` for each endpoint, with cases that only the proposed policy accepts. Neither is a good unit for a decision:

- **An endpoint** can lose two rules at once. One approval would cover both.
- **A case** does not stand for every weakened rule, because the search is bounded. When a policy drops `max-p99-ms: 400` and raises `max-error-pct` from 1 to 5 together, `review gate` shows a case for the p99 limit and none for the error budget. Alone, the error budget gets its case. A reviewer who approves all cases would never have seen it.

Proposed: **one finding is one rule of one endpoint that the proposed policy no longer enforces as strictly, or one removed endpoint.**

| Change | Finding |
| --- | --- |
| A limit is higher, a status set is wider, a check is gone | yes |
| Stricter or equal, also in another form (`min-pct: 99` and `max-error-pct: 1`) | no |
| Neither is stricter: `samples`, another `require-key`, header or media type | yes, marked `NOT_COMPARABLE` |
| An endpoint is removed | yes, one for the endpoint |
| An endpoint is added | no |
| `review` cannot compare the policies (exit 2) | no list and no state: exit 2 |

Each finding shows the case of the report that restoring this rule blocks again, or says that the search found none. `effective` and `STRICTER` in `http_release_gate/environments.py` already hold what a policy applies and which side of a limit is stricter, so the list can become a field of the review report.

## Finding ID

The first 32 hexadecimal digits of the SHA-256 of this object, as JSON with sorted keys and no spaces:

```json
{
  "version": 1,
  "repository_id": 1001,
  "pull_request": 42,
  "head_sha": "<40 digits>",
  "base_policy_sha256": "<64 digits>",
  "report_sha256": "<64 digits>",
  "finding": 1
}
```

- **The binding is in the ID.** A decision names nothing else, so it cannot count for another repository, pull request, commit, report or finding. After a push, the old IDs belong to no finding. No code has to remember to expire them.
- **The base** is `gate.yml` at the tip of the default branch when the job runs, bound by its content. A merge that does not touch the policy keeps the decisions. One that does ends them.
- **128 bits**, so that nobody can search for a commit whose finding gets the ID of an approved one. An ID of eight digits could be hit that way.

## Decisions

A reviewer writes a comment on the pull request. Its first line is the whole command, one of these:

```text
/policy findings
/policy approve 5f0c6f0f3a1f4b0e9f6f2f7f1f0b7c2d
/policy reject 5f0c6f0f3a1f4b0e9f6f2f7f1f0b7c2d
/policy revoke 5f0c6f0f3a1f4b0e9f6f2f7f1f0b7c2d
```

`/policy findings` asks for the list. The lines after the first are free text for people. They are not read, and no output repeats them.

A comment counts as a decision when all of this holds. The facts come from GitHub's API, never from the text:

1. Its author is a user, not a bot, and the author's numeric ID is in the list of reviewers. A login can be renamed and taken by somebody else.
2. The author did not open the pull request and is not the author or committer of one of its commits. Such an entry can be forged in Git, but that only takes a reviewer away.
3. It was never edited (`lastEditedAt` is null). People with write access can edit the comments of others, and the author stays the same. What an edited command still does is below.
4. The first line matches exactly, and the ID is one of the current findings.

**An edited command can only take something away.** An edited `approve` does not count, and an edited `reject` still blocks: a reviewer who corrects a typing error in their reason must not let the finding through. Any edited command also ends that reviewer's earlier approval of the finding, because it may have been the `revoke`. It never ends a rejection.

The state of a finding follows from the **last** decision of each reviewer, in the order of the comment IDs. `revoke` takes back one's own decision only.

| Last decisions | State |
| --- | --- |
| At least one `reject` | `REJECTED`, whatever the others say |
| No `reject`, at least one `approve` | `APPROVED` |
| None, or all revoked | `PENDING` |

The result lists every finding with its state, and is `ALL_APPROVED` only when each one is `APPROVED`. Otherwise it is `REJECTED` when one of them is, and `PENDING` when none is. A pull request without findings is `NO_FINDINGS`, not approved. `authorizes_deployment` is always `false`.

**Nothing is stored.** Each run reads all comments and works out the state anew. An event that arrives twice, late or in another order changes nothing, and two runs that read the same comments come to the same result.

## Trust boundary

| Part | Comes from | Can the pull request change it? |
| --- | --- | --- |
| Workflow and tool version | Default branch, on `issue_comment` | no |
| List of reviewers (`.github/policy-reviewers.yml`) | Default branch | no |
| Base policy | Default branch | no |
| Proposed policy | Head commit, read as data through GitHub's API | yes, this is what is reviewed |
| Report and IDs | Made again by the trusted job in every run | no |
| Author, time and edits of a comment | GitHub's API | no |

- **The list of findings comes from this job only.** A `pull_request` workflow is taken from the pull request, so it could show a harmless text beside the ID of a harmful change. Its summary stays a hint.
- **`issue_comment`** runs the workflow file of the default branch, also for pull requests from forks. `pull_request_target` is not needed, and nothing of the reviewed repository is checked out, installed or run.
- **Two jobs.** One reads and decides with `contents: read` and `pull-requests: read`. The other publishes the finished text with `pull-requests: write`, and reads no policy. There is no secret besides `GITHUB_TOKEN`, whose comments start no new run.
- **One run for each pull request at a time** (`concurrency`). GitHub may drop a waiting run for a newer one. The newer one reads all comments, so no decision is lost.
- **Output:** IDs, positions, names of rules, numeric limits, states and numeric user IDs. No route, header, key, endpoint name or comment text.

| Attempt | Result |
| --- | --- |
| A comment that says "approved by @alice" | not a command |
| Approval by the author, a bot or somebody not in the list | ignored, counted as `not_eligible` |
| Approval copied from another pull request or an older commit | ignored, counted as `stale_or_unknown` |
| Approval that was edited | no approval, counted as `edited` |
| `/policy approve all`, two IDs, an ID in a quote | ignored, counted as `malformed` |
| The pull request adds its author to the list of reviewers | the list of the default branch counts |
| A push while a job runs | the result names the commit that it is about, and #174 has to set its status on that commit |
| The API fails, a page is missing, a file is invalid | exit 2, no state |
| A command on a pull request that is closed or goes into another branch | exit 2, no state |

### What it cannot see

- **A deleted `reject` or `revoke`,** or one that an edit turned into other text. Somebody with write access can do that. It makes no new approval, but one that it had overruled counts again: the approval of another reviewer, or an earlier one of the same reviewer. Only the stored history of #173 can show it.
- **A commit without an account.** GitHub links a commit to a user by its e-mail address. A reviewer who commits with an unknown address keeps their vote.
- **Who sits at the keyboard.** A stolen account is a reviewer.
- **Administrators.** They can change the list and the workflow. [CODEOWNERS](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/about-code-owners) for both files asks a named person first.

## Shape of the implementation

The CLI keeps its offline review and learns nothing about GitHub. The integration is a script beside it, in two parts:

- **Decide:** a pure function from repository, pull request, commits, report, reviewers and comments to the state, without network, clock or environment. All rules above are in it, and the tests run against it.
- **Fetch and publish:** a thin layer that reads the pages of the API and passes them on.

Limits: 64 KiB for the list of reviewers and for each policy, 1 MiB for the report, 5,000 comments. Beyond that it exits 2 and says which limit was reached. The number of reviewers has no limit of its own.

Exit 0 means that the state was worked out, whatever it is. Exit 2 means that there is none. A required check with its own exit code is #174.

## Acceptance cases

One synthetic fixture: a repository, a pull request with two findings, reviewers A and B, author C and outsider D.

| Comments | Finding 1 | Finding 2 |
| --- | --- | --- |
| none | `PENDING` | `PENDING` |
| A approves 1 | `APPROVED` | `PENDING` |
| A approves 1 and 2, B rejects 2 | `APPROVED` | `REJECTED` |
| the same, then B revokes 2 | `APPROVED` | `APPROVED` |
| B rejects 1, B approves 1 | `APPROVED` | `PENDING` |
| A approves 1, A revokes 1 | `PENDING` | `PENDING` |
| B rejects 1, A revokes 1 | `REJECTED` | `PENDING` |
| C or D approves 1 and 2 | `PENDING` | `PENDING` |
| A approves 1, then a new commit | `PENDING` | `PENDING` |
| A approves 1, then the base policy changes | `PENDING` | `PENDING` |
| A approves 1, then the default branch changes elsewhere | `APPROVED` | `PENDING` |
| A approves 1 of another pull request or repository | `PENDING` | `PENDING` |
| A approves 1 and 2, then edits the first comment | `PENDING` | `APPROVED` |
| A approves 1, then is removed from the list | `PENDING` | `PENDING` |
| A approves 1 and 2, B rejects 2, then edits that comment | `APPROVED` | `REJECTED` |
| A approves 1, A revokes 1, then edits the second comment | `PENDING` | `PENDING` |

Each case also runs with every comment delivered twice and in another order, and has to give the same bytes.

## Steps

1. The list of weakened rules as a field of the review report, with its schema. It is useful without this integration too.
2. The deciding function, the fixture and the cases above.
3. An example workflow, tried on a disposable repository, with the setup and its limits in the documentation.

## Questions to settle

1. **Unit:** is one weakened rule the right finding, or should it be one endpoint, as in the report today? With endpoints, step 1 falls away, but one approval can hide several rules.
2. **Base:** #172 asks for the exact base revision. This proposal binds the content of the base policy instead, since the exact commit would end every decision with each merge into the default branch. Is that strict enough?
3. **Rejection:** may one reviewer block a finding until they revoke it or leave the list? The alternative, the last decision of anybody, lets an approval hide a rejection.
4. **Commit authors:** should a reviewer who pushed a commit to the pull request lose their vote, as proposed?
