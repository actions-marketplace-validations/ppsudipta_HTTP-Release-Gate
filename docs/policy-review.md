# Would the new policy let a blocked build pass?

This guide follows the source branch. For installed v1.1.0, use the [tagged guide](https://github.com/ppsudipta/HTTP-Release-Gate/blob/v1.1.0/docs/policy-review.md); later features on main are listed in the [unreleased changelog](../CHANGELOG.md#unreleased).

A checkout team lowers its p95 limit from 250 ms to 200 ms. The same edit drops the p99 limit of 400 ms. Which requests can slip through? Try the built-in example offline with Python 3.10+.

```sh
python -m pip install http-release-gate==1.1.0
http-release-gate review demo
```

The demo deliberately exits **1**. One slow response at 471 ms alongside 19 at 100 ms produces a k6 p95 of 118.55 ms and p99 of 400.51 ms. Only the old policy blocks it. A second example with two responses at 201 ms and 18 at 100 ms goes the other way. The policy became stricter in one respect and weaker in another.

## Replay the same measurements

Run these commands separately from the repository root. The [fixture](../examples/policy-review/) contains a controlled local k6 run with one delayed checkout among 20 requests. Only the relevant metric declarations and points are retained. Tags are stripped.

```sh
d=examples/policy-review
http-release-gate review k6 "$d/main.json" "$d/pr.json" --count 20 --evidence "$d/checkout.ndjson"
```

| Policy | p95 measured | p99 measured | Failed requests | Decision |
| --- | ---: | ---: | ---: | --- |
| Original | 151.81 ms | 751.05 ms | 0/20 | BLOCK on p99 |
| Proposed | 151.81 ms | 751.05 ms | 0/20 | PASS |
| Proposed with just p99 restored | 151.81 ms | 751.05 ms | 0/20 | BLOCK on p99 |

Test that last row yourself. This review exits 0 even though both release decisions are BLOCK.

```sh
http-release-gate review k6 "$d/main.json" "$d/keep-p99.json" --count 20 --evidence "$d/checkout.ndjson"
```

Omit `--evidence` for synthetic examples alone. With `--json`, the optional `observed` field describes the supplied run. The `examples` field holds generated cases, at most one per direction. Each pair in `runs` gives a latency in milliseconds and its repetition count, in the order of the requests. Each pair in `failed_ranges` gives the first and the last request of a run of failures, counted from 1: `[[20, 20]]` when only the twentieth failed, `[]` when none did. `failed_prefix` counts only the failures at the start of the sequence, so it is 0 when the failures come last. A restoration is reported only after changing one setting back and rechecking that example. It may leave other cases uncovered.

## Choose the command for the decision

| Command | Exit 0 | Exit 1 | Exit 2 |
| --- | --- | --- | --- |
| `review` compares two policies | No relaxation found | Newly accepted recorded or synthetic case | Invalid or unsupported input |
| `review history` compares them on [several recorded runs](#replay-a-policy-on-earlier-releases) | No run newly accepted | At least one run newly accepted | Invalid input, or a run that cannot be compared |
| `review mutations` weakens [one limit at a time](#find-limits-that-your-runs-do-not-test) | A recorded run notices each | At least one goes unnoticed | Invalid input, or a run that cannot be read |
| `review coverage` compares a native policy with [an inventory](#compare-a-policy-with-an-inventory) | Every requirement is configured | At least one is not | Invalid input |
| `review environments` compares the native policies of [several environments](#compare-the-policies-of-several-environments) | No open difference | At least one that is not documented | Invalid input |
| `evaluate` applies one policy to saved evidence | PASS | BLOCK | Invalid input or report error |
| `audit` [records a saved review](#keep-a-record-of-a-review) and its files | The record was made | Never | Invalid input, or a report of other files |

**Never use a successful review to approve a deployment.** The search tries selected boundary values, slow request counts and failure counts. It can miss cases and cannot prove equivalence. An intentional relaxation may be reasonable. Ask the reviewer to assess the concrete example, using the [reviewer checklist](#reviewer-checklist-for-an-intentional-relaxation) below. Keep the actual tests and release checks.

```sh
http-release-gate evaluate "$d/main.json" --count 20 --evidence "$d/checkout.ndjson" --json --junit result.xml
```

This example prints a JSON decision, creates a JUnit failure and exits 1. Use a fresh output path on each run. Existing files are protected. Use `pr.json` to reproduce PASS. No requests are sent by either command.

## Reviewer checklist for an intentional relaxation

Not every weakened policy is accidental. Suppose the checkout team above meant to drop the p99 limit: p95 tightens from 250 ms to 200 ms, and `p(99)<=400` is removed on purpose because a rare slow tail is now acceptable. The same synthetic fixture shows what that decision buys and what it gives up. Run each command separately from the repository root:

```sh
d=examples/policy-review
http-release-gate review k6 "$d/main.json" "$d/pr.json" --count 20 --evidence "$d/checkout.ndjson"
# exit 1: NEWLY_ACCEPTED — recorded run BLOCK under the old policy, PASS under the proposed one
http-release-gate evaluate "$d/main.json" --count 20 --evidence "$d/checkout.ndjson"
# exit 1: BLOCK, violated p(99)<=400 ms
http-release-gate evaluate "$d/pr.json" --count 20 --evidence "$d/checkout.ndjson"
# exit 0: PASS
http-release-gate review k6 "$d/main.json" "$d/keep-p99.json" --count 20 --evidence "$d/checkout.ndjson"
# exit 0: NO_RELAXATION_FOUND — restoring only p(99)<=400 makes both policies BLOCK again
```

The last command is the control: it reproduces the suggested restoration (keep the tighter p95, put the p99 limit back) and shows the recorded run blocks again. If the relaxation is intentional, that difference is the decision to approve — not a defect to fix quietly.

Before approving an intentional relaxation, ask for:

- [ ] **Use-case justification.** Why is the weaker rule acceptable now? Name the traffic, users or failure mode it stops protecting, in the PR description — "the gate was flaky" is not a justification.
- [ ] **Reproducible measurements.** The `review` output (or saved JSON) for the old and proposed policies, plus the recorded evidence it replayed, so anyone can rerun the commands above and get the same exit codes.
- [ ] **Compatibility.** What else reads this policy — other jobs, dashboards, alerts, a shared baseline? A relaxation that also changes what a downstream check enforces needs those owners in the review.
- [ ] **Explicit human approval of the rule change itself.** A named reviewer approving the weaker rule, recorded separately from approving the code that carries it.

Keep the three decisions separate. `review` compares two policies and reports whether the proposed one newly accepts a recorded or synthetic case (exit 1) or no relaxation was found in its bounded search (exit 0). `evaluate` applies one policy to saved evidence and returns PASS or BLOCK for that run. The actual deployment gate — live checks, tests and release approval — is a third thing, and neither command replaces it. In particular, **no-relaxation-found (review exit 0) is never automatic release approval**: the search can miss cases, and a policy that did not weaken can still be the wrong policy for the release.

## Use your own k6 data

Save [granular JSON](https://grafana.com/docs/k6/latest/results-output/real-time/json/) from an existing trusted run. Compare two JSON files with only a top-level `thresholds` object, like [main.json](../examples/policy-review/main.json). Use the actual effective limits. The CLI never reads JavaScript, resolves overrides or executes a load test.

- Supported global [thresholds](https://grafana.com/docs/k6/latest/using-k6/thresholds/) are `http_req_duration` with `p(95)` and/or `p(99)` in milliseconds, and `http_req_failed` with `rate` as a fraction. Use one string per statistic in an array with `<` or `<=` and a nonnegative decimal, up to six decimal places. Duration caps are at most one hour. Strict comparisons against zero are rejected. An empty thresholds object can model removal in review. Evaluation requires at least one rule.
- The reader accepts uncompressed newline-delimited Metric and Point records, up to 32 MiB total and 64 KiB per line. Policy files are limited to 64 KiB. Supply an independently known count of 1–10,000 HTTP requests, including failures. Each duration needs exactly one failure point with matching timestamp and tags. Duplicate identities, missing declarations, unmatched points and count mismatches are errors. Other metrics do not enter the decision.
- A run at these limits (10,000 samples, nine tags on each point, 29.6 MiB) was read in 0.55 s with 3 MiB of memory for the data, and evaluated in under 1 ms: median of nine trials, CPython 3.13.18 on Linux x86_64. Memory grows with the number of different tag sets, to 18 MiB when every request has its own. Repeat it from a source checkout with `python tools/benchmark_evidence.py`.
- The failure flag comes from k6, including its expected-response configuration. Duration uses k6's recorded time and interpolated percentiles. A local native gate times the work attempt and uses nearest rank. The two measurements are not interchangeable.
- One tag can select the requests of a threshold: see [thresholds for one group of requests](#thresholds-for-one-group-of-requests).
- Exclude summary exports, other tagged rules, custom metrics and dynamic thresholds. Keep the same request definitions and failure semantics across policies. Use trusted, completed artifacts. A matching count cannot authenticate a run or detect every truncation. Keep raw files private because they can contain URLs and tags.
- In CI, pin the CLI separately from the PR, read the base policy from a trusted revision and pass proposed policy data only. Preserve exit 2 as a failed job. Check the original k6 run status independently.

### Thresholds for one group of requests

A slow checkout can disappear in the p95 of all requests. This [k6 run](../examples/policy-review/groups.ndjson) has 20 fast requests of `search` and 20 of `checkout`, two of which take 500 ms. The base policy limits the checkout, the proposed one drops the selector:

```sh
http-release-gate review k6 "$d/groups-main.json" "$d/groups-pr.json" --count 40 --group checkout=20 --evidence "$d/groups.ndjson"
```

```text
REVIEW | k6 | policy review only
Recorded data | NEWLY_ACCEPTED
  base     BLOCK | 0/40 failures | p95 120.784 ms | p99 500.566 ms | violated: group 1: p(95)<=250 ms
  proposed PASS  | 0/40 failures | p95 120.784 ms | p99 500.566 ms | violated: none
  group 1: 0/20 failures | p95 500.541 ms | p99 500.575 ms
  Restore only group 1: p(95)<=250 ms → BLOCK for this example.
...
```

k6 v2.4.0 wrote the run and came to the same percentiles and verdicts.

- **Selector:** `http_req_duration{name:checkout}` and `http_req_failed{name:checkout}`, with up to 64 letters, digits, `.`, `_` and `-` as the value. Set that name in the k6 script with the [`name` tag](https://grafana.com/docs/k6/latest/using-k6/http-requests/#url-grouping). Another tag, several tags, spaces and URLs exit 2, and so do other kinds of metric. Review those by hand.
- **`--group NAME=COUNT`** gives the number of requests of that group that the test was meant to send, for up to 10 groups. `--count` stays the total. A policy that selects a group without this option, a missing group or another number of requests exits 2. k6 itself passes a threshold that matched no request.
- **A request with another name** belongs to no group. It counts for the thresholds without a selector alone, as does each request of a group too.
- **One decision for the whole run:** a policy blocks when any of its thresholds fails. Synthetic cases describe the whole run, so a removed limit of a group is no finding where another limit still blocks the same case.
- **A report never has the name of a group.** `group 1` is the first `--group` option. With `--json`, each decision has the measurements of the groups in `groups`, and the requests in `runs` are in the order of the groups, with those of no group last.
- The limits for the file, a line and the number of requests are the same, and they bound the memory as before. `evaluate` takes the same options.

### Tie the evidence to its run

A complete file of the wrong run has the right number of requests too. With `--manifest` and `--check`, `review k6` and `evaluate` first compare the evidence with a small manifest:

```sh
http-release-gate evaluate "$d/main.json" --count 20 --evidence "$d/checkout.ndjson" --manifest "$d/checkout.manifest.json" --check checkout-smoke
```

```json
{
  "version": 1,
  "check": "checkout-smoke",
  "count": 20,
  "sha256": "6ed3c119490988b4dbb25085cb7044b0361915431b93bb69c627b5383b7c094c"
}
```

- All four fields are required and there are no others. `check` is a name that you choose for the check: up to 64 letters, digits, `.`, `_` and `-`. Do not build it from a URL, a credential or a tag. `count` is the number of requests that the test was meant to send, not one counted in the file. `sha256` is the hash of the exact evidence file in lowercase. The manifest is limited to 4 KiB.
- The name has to equal `--check`, the count `--count`, and the hash that of the bytes that are parsed. No rule is applied before that. A mismatch, another version or an invalid manifest exits 2. With `--json`, the result names the `check`.
- **A checksum detects a mix-up. It does not prove who made the manifest.** Anyone who can replace both files can make them match. Write the manifest in the trusted job that ran k6, once that job has completed, and let the consuming job take it from there: from an artifact of that run, looked up by its run ID, or from an output of a job it `needs`. Never take it from the pull request, and never make it in the job that reads the evidence. The value of `--check` belongs in the trusted workflow, not in the artifact.

The job that ran k6 can write it with:

```sh
printf '{"version": 1, "check": "checkout-smoke", "count": 20, "sha256": "%s"}\n' "$(sha256sum checkout.ndjson | cut -d ' ' -f 1)" > checkout.manifest.json
```

Without these two options nothing changes.

### Check who signed the manifest

A job that takes its evidence from an artifact store or another workflow can ask for a signature too. The trusted job signs the manifest as an [artifact attestation](https://docs.github.com/en/actions/concepts/security/artifact-attestations) with [`actions/attest`](https://github.com/actions/attest), and `evaluate` or `review k6` checks it before any rule is applied:

```sh
http-release-gate evaluate main.json --count 20 --evidence checkout.ndjson \
  --manifest checkout.manifest.json --check checkout-smoke \
  --attestation checkout.sigstore.jsonl --trusted-root trusted_root.jsonl \
  --producer producer.yml --producer-run 4711
```

`producer.yml` says who may sign, spelled as on GitHub. `gh api repos/example/shop --jq .id` prints the ID, which stays the same when a repository is renamed and is never given to another one:

```yaml
version: 1
repository: example/shop
repository-id: 1001
workflow: .github/workflows/load-test.yml
ref: refs/heads/main
```

- **Install the [GitHub CLI](https://cli.github.com/)** (`gh`, tried with 2.108.0) in that job and pin its version. It checks the signature, without a network and without your token. The Python package gets no new dependency.
- **`--attestation`** is the bundle that `actions/attest` wrote or `gh attestation download` fetched. Keep its ending, `.json` or `.jsonl`.
- **`--trusted-root`** is the output of `gh attestation trusted-root`. Make it yourself and keep it, like `producer.yml`, in the trusted revision. Never take either file from the pull request. New evidence fails after GitHub has changed its keys, until you make the file again.
- **The three options belong together**, and need `--manifest`. A job that wants signed evidence passes them in its trusted workflow, so that a pull request cannot leave them out.
- **`--producer-run` and `--producer-revision`** name the run and the full commit SHA. Without the run, an older run with a valid signature is accepted too. The output says which of the two was not checked.
- **Self-hosted runners** are refused, since other jobs may share the machine.
- Anything that does not match, and a `gh` that is missing or needs more than 30 seconds, exits 2. The message names the step and repeats nothing from a file or from `gh`. The limits are 1 MiB for the attestation, 256 KiB for the trust root and 4 KiB for `producer.yml`.

With `--json`, `provenance` is `VERIFIED` with the repository, workflow, ref, run and commit, or `NOT_REQUESTED` for a manifest without these options.

**A valid signature says who wrote the manifest. It approves nothing.** It does not say that the workflow measured the right service, and everyone who can change that workflow on the named ref can sign. Protect the branch, and let the job run no code of a pull request between the test and the signature. A public repository signs into a public log, which keeps the names of the repository and the workflow, the commit and the digest of the manifest for good, but not the evidence. The [design](proposals/signed-evidence-163.md) has the reasons.

## Replay a policy on earlier releases

One run says little about a policy that has judged many releases. `review history` applies both policies to a fixed list of recorded runs. This [made-up fixture](../examples/policy-review/history/) in k6's format has three releases with 20 requests each:

```sh
http-release-gate review history "$d/main.json" "$d/pr.json" --manifest "$d/history/history.json" --check checkout-smoke --evidence "$d/history" --markdown
```

> ### Policy replay: REVIEW
>
> The proposed policy accepts a recorded run that the base policy blocks. Recorded runs of the check `checkout-smoke`: 1 newly accepted, 1 newly blocked, 1 same decision, 0 invalid.
>
> | Release | Change | Base | Proposed | Failures | p95 | p99 |
> | --- | --- | --- | --- | --- | --- | --- |
> | `2026-12-01` | newly accepted | BLOCK: p(99)<=400 ms | PASS | 0/20 | 150.65 ms | 631.73 ms |
> | `2026-12-08` | newly blocked | PASS | BLOCK: p(95)<=200 ms | 0/20 | 221.15 ms | 223.43 ms |
> | `2026-12-15` | same decision | PASS | PASS | 0/20 | 118.05 ms | 118.81 ms |
>
> - `2026-12-01`: restoring only `p(99)<=400 ms` blocks it.
>
> Only these runs were compared. This summary never approves a deployment.

The history lists each release with the [manifest](#tie-the-evidence-to-its-run) of its run, unchanged:

```json
{
  "version": 1,
  "runs": [
    {"release": "2026-12-01", "manifest": {"version": 1, "check": "checkout-smoke", "count": 20, "sha256": "d4d7733f563269d4a5f1c89c040afa2b272a9f14337f201d07738f09b47870e8"}}
  ]
}
```

- **Evidence:** `--evidence` is a folder here. The run of the release `2026-12-01` is its file `2026-12-01.ndjson`. A release name has up to 64 letters, digits, `.`, `_` and `-`, and is printed: do not build it from a URL or a customer's name.
- **An invalid run** has no decision and never counts as unchanged. The file is missing, has another hash or is no complete supported run, and the report says which. The other runs are still compared. Try it with `mixed-up.json` in the same folder.

| Exit | Meaning |
| --- | --- |
| 0 | Every run was compared, and none is newly accepted |
| 1 | Every run was compared, and at least one is newly accepted |
| 2 | At least one run is invalid, whatever the others show. The report is printed and `review` is `INCOMPLETE` |
| 2 | A policy, an option or the history itself is invalid. Nothing is printed to standard output |

- **The history itself is invalid** with another check than `--check`, a release or a hash that is listed twice, an unknown field, or more than the limits.
- **Limits:** 50 runs, 100,000 requests and 128 MiB of evidence in total, and 64 KiB for the history. Those of a single run apply to each run too. The report has at most one entry for each run, with measurements and limits only.
- **Policies:** thresholds for all requests. A selector for a group exits 2.
- **Recorded runs only.** Made-up cases are not searched for. Use `review k6` for them, with or without a run.
- **`--format json-v1`** prints a versioned report with a [JSON Schema](policy-history-v1.schema.json) of its own. `--json` is not available in this mode.
- **Trust:** take the history from a trusted revision, never from the pull request: whoever chooses the runs chooses the result, and whoever can replace the history and the files can make the hashes match. The hashes detect a mix-up, such as two runs in each other's place. They authenticate nothing.

[This example workflow](../examples/github-policy-history.yml) replays a change of `policy/k6.json` in a pull request. It takes the base policy and the history from the base commit and the evidence from an artifact of a trusted run. It needs the proposed v1.2.0 release too. Raw evidence can contain URLs and tags, and anyone who can read a repository can download its artifacts, so remove the tags first or keep the files in a private place.

## Find limits that your runs do not test

A policy can have a limit that no recorded run has ever come near. `review mutations` weakens one limit of a k6 policy at a time and shows whether any run of the [history](#replay-a-policy-on-earlier-releases) notices:

```sh
http-release-gate review mutations "$d/main.json" --manifest "$d/history/history.json" --check checkout-smoke --evidence "$d/history"
```

```text
GAPS_FOUND | k6 | 2 of 6 supported mutations detected by 3 recorded runs, 0 unsupported | check checkout-smoke

2026-12-01 | BLOCK | violated: p(99)<=400 ms
2026-12-08 | PASS | violated: none
2026-12-15 | PASS | violated: none

p(95)<=250 ms removed | UNDETECTED | no run exceeds the limit
p(95)<=250 ms doubled to p(95)<=500 ms | UNDETECTED | no run exceeds the limit
p(99)<=400 ms removed | DETECTED | PASS instead of BLOCK for 2026-12-01
p(99)<=400 ms doubled to p(99)<=800 ms | DETECTED | PASS instead of BLOCK for 2026-12-01
rate<0.05 removed | UNDETECTED | no run exceeds the limit
rate<0.05 doubled to rate<0.1 | UNDETECTED | no run exceeds the limit
```

- **The mutations** are always the same: each limit removed, then doubled, in the order of the policy, so at most six. A doubled `rate` is at most 1 and a doubled duration at most one hour. The policy file is only read.
- **`DETECTED`** means that the decision changes from BLOCK to PASS on at least one run.
- **`UNDETECTED`** means that these runs do not show what the limit does. When no run exceeds it, add one that does, for example of a build that is slow or failing on purpose. When a run exceeds it and stays blocked, add one that exceeds this limit alone.
- **`UNSUPPORTED`** means that there is no looser limit, such as twice `rate<=0`.
- **The counts** are the detected mutations out of the supported ones, which are the detected and the undetected. They are about these runs. They do not say that a limit is right, that a check is complete or how likely a bad release is.
- **Exit codes:** 0 when every supported mutation is detected, 1 when at least one is not, 2 for an invalid run or invalid input. With an invalid run the report is printed as `INCOMPLETE`.
- The history, the limits, the trust in it and the output options are those of `review history`. Each mutation is applied to the same measurements as the original policy. The JSON report has a [schema](policy-mutations-v1.schema.json) of its own.
- **Recorded runs only.** No made-up case is counted. Response checks of a native policy are not covered, since no saved evidence has single responses. See what removing one lets through with [`review gate`](#response-checks).

## Review a native YAML change

```sh
http-release-gate review gate examples/policy-review/base.yml examples/policy-review/change.yml
```

With 19 samples, one failure gives 94.74% success. With 20 samples, it gives 95%. A sample change alone can affect a decision. The search compares prefixes of a shared synthetic sequence. It places the adverse samples first and, when the sample counts differ, also last: with `min-pct: 100`, going from 20 samples to 19 hides a failure of the twentieth request. Here it also finds a p95 change caused by nearest rank.

Use GET endpoints with unchanged port, routes and effective timeouts. Supported fields are name, route, timeout-ms, samples, min-pct or max-error-pct, max-p95-ms and max-p99-ms, and the response checks below. `expect-json` requires manual review and exits 2. For more than one endpoint, see [policies with several endpoints](#policies-with-several-endpoints). The standalone archive needs PyYAML for this mode.

### Response checks

Removing one line can let a login page pass as a healthy API. Here the proposed policy no longer has `require-key: status`:

```sh
http-release-gate review gate examples/policy-review/with-key.yml examples/policy-review/without-key.yml
```

```text
REVIEW | hrg | policy review only
Synthetic response | NEWLY_ACCEPTED | require-key | every request gets the same HTTP 200
  base     BLOCK | 20/20 failures | p95 0 ms | p99 0 ms | violated: min-pct 95 | response: missing_key
  proposed PASS  | 0/20 failures | p95 0 ms | p99 0 ms | violated: none | response: ok
  Restore only require-key → BLOCK for this example.
```

An empty list can pass in the same way. Here the proposed policy no longer has `min-items: 1`:

```sh
http-release-gate review gate examples/policy-review/list.yml examples/policy-review/list-change.yml
```

```text
REVIEW | hrg | policy review only
Synthetic response | NEWLY_ACCEPTED | min-items | every request gets the same HTTP 200
  base     BLOCK | 20/20 failures | p95 0 ms | p99 0 ms | violated: min-pct 95 | response: items_out_of_range
  proposed PASS  | 0/20 failures | p95 0 ms | p99 0 ms | violated: none | response: ok
  Restore only min-items → BLOCK for this example.
```

- Supported checks are `expect-status`, `expect-content-type`, `require-header`, `require-key`, `expect-type`, `min-items` and `max-items`. `expect-json` is not, even where both policies have it.
- For each check that differs, the review makes up a response that satisfies the new policy and, where it can, everything of the old one but this check. A stricter policy gets the opposite case, `NEWLY_BLOCKED`, which does not change the exit code.
- For a type or a length, that response has a minimal value at the required key, nested keys included: one of another type, or an array of zeros just outside the old limit.
- A restoration is suggested only if the restored policy is valid. Where 5 to 10 items become 1 to 3, a minimum of 5 alone would contradict the maximum of 3, so no single setting is named.
- A live check reads at most 64 KiB of a response. Where only a longer array could tell the two policies apart, there is no case to show.
- The classifier of the live check reads that response from memory. Nothing is sent or received, and no saved response is accepted as input.
- With `--json`, the cases are in `response_examples`, which is absent when there are none. An entry gives the name of the `check`, the `status` code and the `outcome` under each policy. It never holds a header, a key, a type, a length or a body.
- Every request of a case gets the same response at 0 ms. It shows what the check no longer stops, not how many such responses a success limit tolerates.

### Every weakened rule

A case shows one way in which a policy got weaker, not each of them. Where a policy drops `max-p99-ms: 400` and raises `max-error-pct` from 1 to 5, the search finds a case for the p99 limit and stops. With `--format json-v1`, `weakened` has both rules:

```json
[
  {"check": "error-budget", "result": "LOOSER", "base": 1, "proposed": 5, "cases": []},
  {"check": "max-p99-ms", "result": "REMOVED", "base": 400, "proposed": null, "cases": [1]}
]
```

- **`result`:** `LOOSER` is a higher limit, a lower minimum, more statuses or `number` in place of `integer`. `REMOVED` is a check that the proposed policy does not have. `NOT_COMPARABLE` has no stricter side: another number of `samples`, another `require-key`, header, content type or type, and a type or length that now belongs to another `require-key`.
- **`cases`** are the places in `synthetic`, counted from 1, of the cases that this rule blocks again when it is put back alone. `[]` means that the search found none, not that the change is harmless.
- **Values** are what a live check applies, defaults included. `min-pct: 99` equals `max-error-pct: 1`: both are an `error-budget` of 1%. A key, a header, a content type and a type are never printed, so their values are `null`.
- **Each rule is judged by itself.** A removed `max-p95-ms: 300` is listed also when the proposed policy has `max-p99-ms: 200`, which covers it.
- The list changes neither the result nor the exit code. `--json` has it too, without `cases`, and leaves it out when it is empty.

### Policies with several endpoints

Each endpoint is reviewed by itself, so a stricter one never hides a weaker one:

```sh
http-release-gate review gate examples/policy-review/suite.yml examples/policy-review/suite-change.yml
```

```text
REVIEW | hrg | policy review only

Endpoint 1 (checkout) of the base policy, 2 of the proposed one | REVIEW
Synthetic example | NEWLY_ACCEPTED | 1 × 401 ms, 19 × 100 ms
  base     BLOCK | 0/20 failures | p95 100 ms | p99 401 ms | violated: p(99)<=400 ms
  proposed PASS  | 0/20 failures | p95 100 ms | p99 401 ms | violated: none
  Restore only p(99)<=400 ms → BLOCK for this example.
...
Endpoint 2 of the base policy, 1 of the proposed one | NO_RELAXATION_FOUND

Endpoint 3 (search) of the base policy | REMOVED | the proposed policy does not check it

Endpoint 3 of the proposed policy | ADDED | nothing to compare it with
```

- The route identifies an endpoint, in any order. When a policy checks a route more than once, the `name` tells the entries of that route apart. Two entries with the same route and name, or both without a name, exit 2.
- The result is `REVIEW` when it is for one endpoint, or when an endpoint was removed: the proposed policy accepts anything there. An added endpoint is listed as not compared and does not change the exit code.
- A changed route is one removed endpoint and one added. When both policies have a single endpoint, a changed route still exits 2.
- A changed port or `readiness` section, a changed timeout of a matched endpoint or an unsupported field in any endpoint exits 2 for the whole policy. There is no partial report.
- With `--json`, the results are in `endpoints` instead of `examples` and `response_examples` at the top level. An entry has the positions `base` and `proposed`, counted from 1 or `null`, the `name` if there is one, and `match`: `MATCHED`, `REMOVED` or `ADDED`. A matched one also has its own `review` and examples. A route is never printed. Two policies with one endpoint each keep the format above.

## Compare a policy with an inventory

A policy can be valid and still leave out an endpoint that the team expects. `review coverage` compares what a native policy configures with a list that the team keeps apart from it:

```yaml
version: 1
endpoints:
  - id: checkout
    requires: [max-p95-ms, max-p99-ms]
  - id: search
    requires: [error-budget, require-key]
  - id: payment
    requires: [expect-status, error-budget]
```

```sh
http-release-gate review coverage examples/policy-review/inventory.yml examples/policy-review/suite.yml
```

```text
GAPS_FOUND | 3 of 6 required checks configured, 3 missing, 0 unsupported

checkout | COVERED | every required check is configured
  COVERED     max-p95-ms
  COVERED     max-p99-ms
search | PARTIAL | the policy has the endpoint, but not every required check
  COVERED     error-budget
  MISSING     require-key
payment | MISSING | the policy has no endpoint with this name
  MISSING     expect-status
  MISSING     error-budget

Endpoints that the inventory does not have: 1 without a name.
```

- **The `id`** is the `name` of an endpoint in the policy, with up to 64 letters, digits, `.`, `_` and `-`. Routes are not compared or printed. When several endpoints of the policy have that name, the entry is `AMBIGUOUS` and nothing of it is covered.
- **Requirements** are `expect-status`, `expect-content-type`, `require-header`, `require-key`, `expect-json`, `expect-type`, `min-items`, `max-items`, `max-p95-ms`, `max-p99-ms` and `error-budget`, which `min-pct` or `max-error-pct` meets. Any other name is `UNSUPPORTED`: it stays in the total and is never covered.
- **Only what the policy writes down counts.** A live check wants status 200 and 95 % success by itself, but a missing `expect-status` or `error-budget` is still reported, since nobody chose the value. The value itself is not judged.
- **The count** is the covered requirements out of all in the inventory. A configured check is no proof that it detects anything: that needs measurements, as in [the mutations of a k6 policy](#find-limits-that-your-runs-do-not-test).
- **Extra endpoints** of the policy are listed and do not change the exit code. The order of the endpoints in the policy changes nothing.
- **Exit codes:** 0 when everything is covered, 1 when something is not, 2 for an invalid inventory or policy. An `id` or a requirement that is listed twice is invalid. An inventory has at most 100 endpoints with 20 requirements each and 64 KiB.
- `--markdown` prints a summary for a job page, and `--format json-v1` a report with a [JSON Schema](policy-coverage-v1.schema.json).

[This example workflow](../examples/github-policy-coverage.yml) checks a pull request that changes `gate.yml`. The inventory comes from the base commit. It needs the proposed v1.2.0 release too.

## Compare the policies of several environments

Teams often keep one policy for each environment. `review environments` shows where they differ, so that a missing check or an unintended limit is noticed before a policy is promoted:

```sh
d=examples/policy-review/environments
http-release-gate review environments development=$d/development.yml staging=$d/staging.yml production=$d/production.yml --differences $d/differences.yml
```

```text
OPEN_DIFFERENCES | 7 checks in 3 environments: 2 same, 3 different, 1 missing, 1 incompatible | 1 documented, 4 open

checkout
  check       result     development  staging  production  strictest
  route       same       value 1      value 1  value 1     -
  max-p95-ms  different  300          300      250         production
  max-p99-ms  missing    500          500      absent      development, staging

search
  check        result                     development  staging  production  strictest
  route        same                       value 1      value 1  value 1     -
  max-p95-ms   different, documented (1)  800          300      300         staging, production
  require-key  different                  value 1      value 1  value 2     -
  min-items    incompatible               1            1        1           -
```

- **Selection:** each environment is a `NAME=FILE` argument, two to ten of them. No file is found by its name, and no environment is contacted.
- **Identity:** endpoints are matched by their `name`. Each needs one of up to 64 letters, digits, `.`, `_` and `-` that is unique in its file; otherwise the comparison ends with exit 2. An endpoint that some environments do not have is one line, `endpoint`, and the others are still compared.
- **Values** are what a live check applies. A default is marked as one, and a check that no environment writes down is left out. `min-pct: 99` equals `max-error-pct: 1`: both are an `error-budget` of 1%. `port` and `readiness` are not compared.
- **Results:** `same`, `different`, `missing` where an environment with the endpoint has no such check, and `incompatible` for `expect-type`, `min-items`, `max-items` or `expect-json` on different values of `require-key`, whose numbers mean different things.
- **Direction:** there is none. No environment is the reference, and the order of the arguments changes only the order of the columns. `strictest` names the environments with the lowest `error-budget`, `timeout-ms`, `max-p95-ms`, `max-p99-ms` or `max-items`, the highest `min-items`, or the statuses that all the others allow too. It never says which environment should be the strictest.
- **Privacy:** limits, sample counts and statuses are printed. Routes, keys, headers, content types, types and JSON values can be private, so a report only says which environments agree: those with the same `value 1`.

### Write down an intended difference

```yaml
version: 1
differences:
  - id: search
    check: max-p95-ms
    environment: development
    value: 800
    reason: The development database is small and has no cache
```

- An entry holds the `value` that its environment has now. When it changes, the difference is open again: an intended 800 ms that becomes 8000 ms is a finding.
- A difference is documented when all environments without a matching entry agree. If staging and production differ too, the entry above is not enough.
- `check` is a name from the first column. `value` is written as in the policy, with the percentage of allowed failures for `error-budget` and `null` for a check that is absent. For `endpoint` it is `present` or `null`.
- Entries that match nothing are listed by their number and change nothing else, so one list serves comparisons of any two environments. The report never prints a `reason`.

**Exit codes:** 0 when every difference is documented or there is none, 1 when one is open, 2 for an invalid selection, policy or list. A policy has at most 20 endpoints and 64 KiB, the list 200 entries and 64 KiB. `--markdown` prints a summary for a job page without the checks that are the same, and `--format json-v1` a report with a [JSON Schema](policy-environments-v1.schema.json).

This is a comparison of files. It does not decide on a promotion: keep the gate that runs against each environment.

## Show the result on a CI job page

`--markdown` prints the same result as a summary for a job page, in place of `--json`:

```sh
http-release-gate review k6 "$d/main.json" "$d/pr.json" --count 20 --evidence "$d/checkout.ndjson" --markdown
```

> ### Policy review: REVIEW
>
> The proposed policy accepts something that the base policy blocks.
>
> | Case | Policy | Decision | Failures | p95 | p99 | Violated |
> | --- | --- | --- | --- | --- | --- | --- |
> | **Recorded run**: newly accepted | base | BLOCK | 0/20 | 151.805 ms | 751.049 ms | p(99)<=400 ms |
> |  | proposed | PASS | 0/20 | 151.805 ms | 751.049 ms | none |
> | **Synthetic example**: newly accepted (1 × 471 ms, 19 × 100 ms) | base | BLOCK | 0/20 | 118.55 ms | 400.51 ms | p(99)<=400 ms |
> |  | proposed | PASS | 0/20 | 118.55 ms | 400.51 ms | none |
> | **Synthetic example**: newly blocked (2 × 201 ms, 18 × 100 ms) | base | PASS | 0/20 | 201 ms | 201 ms | none |
> |  | proposed | BLOCK | 0/20 | 201 ms | 201 ms | p(95)<=200 ms |
>
> - Recorded run: restoring only `p(99)<=400 ms` blocks it.
> - Synthetic example (1 × 471 ms, 19 × 100 ms): restoring only `p(99)<=400 ms` blocks it.
>
> A bounded search can miss cases. This summary never approves a deployment.

- A recorded run and made-up cases never share a row. The recorded run is listed even when both policies decide the same, so a synthetic finding beside it stays visible. Without `--evidence` the summary says that no recorded run was compared.
- With several endpoints, those that need a review come first with a table each. The others get one line.
- The exit codes are the same. After exit 2 nothing is printed to standard output.
- The summary holds measurements, limits, the names of response checks, the name of a manifest's check and the `name` of an endpoint, each name in a code span. It never holds a route, a header, a key, a tag or a path.

[This example workflow](../examples/github-policy-review.yml) targets the proposed v1.2.0 release (`--markdown` is unreleased on main; wait for that version to be published or use a trusted source build). It reviews a change of `gate.yml` in a pull request, with read access to the repository only. It takes the base policy from the base commit and both files as data. A finding ends with exit 1, so the check is red until a reviewer has looked at it: do not make it a required one if an intentional relaxation may merge. On `pull_request`, GitHub takes the workflow file from the pull request too, so have changes of `.github/workflows` approved with [CODEOWNERS](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/about-code-owners).

## Decide on single findings in a pull request

An approval of the whole pull request does not say that the reviewer saw the p99 limit go. With [this example workflow](../examples/github-policy-approvals.yml), a reviewer accepts or rejects each [weakened rule](#every-weakened-rule) of `gate.yml` by its ID, in comments on the pull request. It needs the proposed v1.2.0 release, the first one with `tools/policy_approvals.py`: wait for it, or pin a commit of main that you have read.

1. Copy the workflow to `.github/workflows/` on the default branch. GitHub runs it from there, also for pull requests from forks.
2. List the reviewers in `.github/policy-reviewers.yml` on the default branch, with the numeric ID of each account (`gh api users/LOGIN --jq .id`), since a login can change hands:

   ```yaml
   reviewers:
     - 1001 # alice
     - 1002 # bob
   ```

3. Have changes of both files approved with [CODEOWNERS](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/about-code-owners). Whoever can change them can change who decides.

The first line of a comment is the command. Lines after it are for people and are not read:

| Command | Effect |
| --- | --- |
| `/policy findings` | Shows every finding with its ID and state. Anybody who can comment may ask. |
| `/policy approve ID` | Accepts this finding. |
| `/policy reject ID` | Blocks this finding, whatever others say, until the same reviewer revokes or approves. |
| `/policy revoke ID` | Takes back one's own decision. |

Each command gets a new comment with the state of all findings, for the commit that it names. A finding is `PENDING`, `APPROVED` or `REJECTED`:

- **Who counts:** a user in the list who did not open the pull request and wrote none of its commits. Bots never count.
- **A new commit ends every decision,** and so does a change of `gate.yml` on the default branch: the IDs are new, and an old one belongs to no finding.
- **An edited comment** never approves. An edited `reject` still blocks.
- **No state:** a closed pull request, one into another branch, a policy that `review gate` cannot compare or an incomplete answer of the API. The job fails and the comment says that no finding counts as approved.

What it does not do:

- It is no required check and approves no deployment. A pull request with a pending finding can be merged.
- It stores nothing. A deleted `reject` leaves no trace, and an approval that it had overruled counts again.
- It reads comments of the conversation only, not reviews or comments on lines of the diff.

The [proposal](proposals/finding-approvals-172.md) has the trust boundary and each rule.

## Planned policy intelligence features (not implemented)

Current review compares supported policies with a bounded search and, optionally, recorded k6 runs. Future work includes [trusted guardrails](https://github.com/ppsudipta/HTTP-Release-Gate/issues/158).

Future [exception tracking](https://github.com/ppsudipta/HTTP-Release-Gate/issues/161) and [authenticated evidence](https://github.com/ppsudipta/HTTP-Release-Gate/issues/163) will be separate bounded capabilities. None automates release approval. See the [roadmap](../ROADMAP.md#planned-feature-backlog) or contribute a [sanitized reproducible example or screenshot](https://github.com/ppsudipta/HTTP-Release-Gate/issues/166).

## Read the result in another tool

`--format json-v1` prints the same result in a versioned form, in place of `--json`. The [v1 JSON Schema](policy-review-v1.schema.json) describes every field. It always has the same shape, for `k6` and `gate`, with one endpoint or several:

```sh
http-release-gate review k6 "$d/main.json" "$d/pr.json" --count 20 --evidence "$d/checkout.ndjson" --format json-v1
```

The [output of this command](../examples/policy-review/review-v1.json) and that of a [review with several endpoints](../examples/policy-review/suite-review-v1.json) are in the repository. Shortened, with `base` and `proposed` left empty:

```json
{
  "schema_version": 1,
  "engine": "k6",
  "review": "REVIEW",
  "authorizes_deployment": false,
  "findings": [
    {
      "match": "MATCHED",
      "base_position": 1,
      "proposed_position": 1,
      "name": null,
      "review": "REVIEW",
      "weakened": null,
      "recorded": {"check": null, "provenance": null, "change": "NEWLY_ACCEPTED", "base": {}, "proposed": {}, "restorations": ["p(99)<=400 ms"]},
      "synthetic": [{"kind": "sequence", "change": "NEWLY_ACCEPTED", "restorations": ["p(99)<=400 ms"]}]
    }
  ]
}
```

- **`findings`** has one entry for each endpoint, in the order of the base policy with added endpoints last. A pair of k6 policies has exactly one entry.
- **`weakened`** lists [every weakened rule](#every-weakened-rule) of an endpoint. It is `null` for k6 policies.
- **`recorded`** is the supplied run under both policies, also when they decide the same. It is `null` without `--evidence`. `provenance` in it says who [signed the manifest](#check-who-signed-the-manifest), and is `null` without a manifest.
- **`synthetic`** holds made-up cases that the policies decide differently. A `sequence` gives the requests in order and which of them fail. A `response` names the check that differs. The list is `[]` when the bounded search found nothing.
- **`restorations`** are settings that were put back alone and tested again: each blocks that case.
- **`groups`** in a decision has the measurements of each [k6 group](#thresholds-for-one-group-of-requests), and is `[]` without groups.
- **Units:** names that end in `_ms` are milliseconds. A limit is text with its unit, such as `p(99)<=400 ms`. `rate` is a fraction of the requests and `min-pct` a percentage.
- **A removed or added endpoint** is not compared, so it has no cases. Its missing position is `null`, and so is the `review` of an added one.
- **`authorizes_deployment` is always `false`.** `NO_RELAXATION_FOUND` means that a bounded search found nothing. Never use it to approve a release.
- The report holds limits, measurements, setting names, status codes, the `name` of an endpoint and the name of a manifest's check. It never holds a route, a URL, a tag, a header, a key, a body or a path. The exit codes are the same, and after exit 2 nothing is printed to standard output.

**Compatibility.** Within version 1, a release may add fields, and new values of `kind`, `setting` and `outcome`: ignore the ones that you do not know. Removing or renaming a field, or changing its meaning or unit, makes a version 2 with a format name of its own. The schema refuses fields that it does not list, so validate a report with the schema of the release that wrote it. `--json` keeps its format and has no version.

## Keep a record of a review

A job log disappears, and a saved report does not say which files it is about. `audit` repeats a saved review and records what it was made from:

```sh
d=examples/policy-review
run="--evidence $d/checkout.ndjson --manifest $d/checkout.manifest.json --check checkout-smoke"
http-release-gate review k6 "$d/main.json" "$d/pr.json" --count 20 $run --format json-v1 > review.json
http-release-gate audit review.json "$d/main.json" "$d/pr.json" $run --run 4711 --approval review-815
```

```text
AUDIT RECORD

Verified
Deployment     NOT_AUTHORIZED
Review         REVIEW (k6)
Recorded runs  1 newly accepted, 0 newly blocked, 0 same decision, 0 invalid
Made-up cases  1 newly accepted, 1 newly blocked
Check          checkout-smoke
Tool           http-release-gate 1.1.0
Report         policy-review-v1

File      SHA-256
report    fcdc001c5c7b56694b6b1dbb061bde4379e44c3cafa8496fedf98cac5088a98c
base      69568b95386ad8052be0f708e2266fc0597e9bb96ba28d5dff5448850b8f1980
proposed  e0f3336774023e042a69555046e61545d4cfde48d1428043637aa3e827e72079
manifest  ab5e496807de43622a20de967898f50f7a956803d285e231b7e42d7aac29cad0

Release  Requests  Base                  Proposed  SHA-256 of the evidence
-        20        BLOCK: p(99)<=400 ms  PASS      6ed3c119490988b4dbb25085cb7044b0361915431b93bb69c627b5383b7c094c

Supplied, not verified
run                     4711
approval                review-815
...
```

- **Reports:** those that `review k6`, `review gate` and `review history` print with `--format json-v1`. Give `audit` the same policies and options. The number of requests comes from the manifest. Without a recorded run, repeat `--count`.
- **A recorded run needs its [manifest](#tie-the-evidence-to-its-run)**, in the review too, so that the record can name its check. A review of a [signed manifest](#check-who-signed-the-manifest) is refused for now, since `audit` does not check signatures.
- **`--format json-v1`** prints the record with a [JSON Schema](policy-audit-v1.schema.json), and `--markdown` a summary for a job page. No time is written, so the same files and options give the same bytes.
- **Exit codes:** 0 when the record was made, whatever the review found. 2 when a file is invalid or anything does not match, with nothing on standard output.

| Part of the record | Where it comes from |
| --- | --- |
| `sha256` | Computed from the bytes that were read, each file once |
| `review`, `check` | Found again by `audit`. A report that differs in any value is refused |
| `evaluations` | PASS or BLOCK of each policy on each recorded run, as `evaluate` gives it. Made-up cases are not here. The decision of a policy without a limit is `null` |
| `invalid_inputs` | Runs of a history that have no decision, and why. Any other invalid input means that there is no record |
| `supplied` | **Not verified:** copied from `--release`, `--revision`, `--run` and `--approval` |
| `deployment` | Always `NOT_AUTHORIZED` |
| `limitations` | What the record does not show, as fixed names. The text output explains each |

- **An approval is a claim.** `--approval` names one that was given elsewhere, such as the ID of a pull request review. `audit` does not look it up. `null` means that none was named.
- **Integrity:** the digests detect a mix-up or a later change of a file. They do not say who made a file, and anyone can write another record. Take the policies and the manifest from a trusted revision or job, and keep the record where the pull request cannot replace it.
- **Versions:** only version 1 of a report is read. A later release can find other made-up cases, so make the record with the release that wrote the report. The record names its version.
- **Retention:** a record has limits, decisions, digests and the names that you choose, but no route, URL, tag, header, body or endpoint name. It can be kept longer than the evidence, which stays private. To check a record again, you need all its files: once the evidence is deleted, only the digest is left. `audit` stores and uploads nothing.
- **Limits:** 1 MiB for the report. The other files have the limits of the review.

## Where this fits

Use k6 for traffic scenarios and run thresholds, an API monitor for recurring checks, a specification diff for contract changes and a rollout controller for traffic promotion. HTTP Release Gate can also check a local service directly. Its policy review holds the measurements fixed, changes the rules and tests individual restorations. To compare measurements from two builds under a fixed policy instead, use [compare](usage.md#compare-saved-reports).
