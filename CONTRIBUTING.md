# Contributing

HTTP Release Gate is a lightweight, predictable release-policy review and CI validation tool that runs locally with Python 3.10+ and no required cloud accounts. YAML configuration uses PyYAML. Read the [Road to v2.0](ROADMAP.md) for engineering priorities and the [performance engineering approach](docs/performance.md) for benchmark contributions.

1. Check open issues and pull requests. For a large change, discuss the use case before coding.
2. Fork the repository and create a short branch based on main.
3. Reproduce the issue with a local fixture, make a focused change, and add a regression test.
4. Run the checks below. Explain the behaviour before and after, the commands run and any checks you could not run.

```sh
python3 -m pip install "PyYAML>=6.0.2,<7"
python3 -m unittest discover -s tests -v
python3 -m http_release_gate.lab --scenario regression
python3 -m http_release_gate.lab --scenario healthy
python3 -m http_release_gate --demo healthy --format json
```

Also run `python3 -m http_release_gate --demo regression --format json` separately. Expect exit 1 and three HTTP 503s. The Kubernetes wrapper tests use a fake kubectl on POSIX platforms. No cluster is needed.

Use synthetic data and loopback servers. Never include credentials, real customer data, internal hostnames or production logs. Keep the lab's expected-rollback exit behaviour separate from the CI gate. Document CLI changes in [the reference](docs/usage.md).

For [planned policy-intelligence features](ROADMAP.md#planned-feature-backlog), agree on supported inputs, evidence trust and exit semantics before a large implementation. Include a reproducible finding, unchanged/stricter control, invalid cases, deterministic output, resource bounds and regression tests. Separate recorded evidence from synthetic cases, structural coverage from measured coverage, and review outputs from deployment approval. Do not weaken security checks merely to pass CI.

You can also [share a sanitized local or real-world screenshot and reproducible result](https://github.com/ppsudipta/HTTP-Release-Gate/issues/166) with explicit permission to publish and optional attribution.

A useful first contribution is a focused test for an uncovered HTTP edge case. Check the [issue list](https://github.com/ppsudipta/HTTP-Release-Gate/issues) for suggestions.

## Claim an issue

On an open, unassigned issue labelled **help wanted** or **good first issue**, post `/assign` or `/claim` as a new comment by itself. Wait for confirmation before starting. Use `/unassign` to release your own assignment. Commands cannot name another person. Editing an old comment does not run a command.

If someone has already expressed interest, there is linked work, or the thread needs review, a maintainer will check it. A standalone comment such as "I want to work on this" or "Please assign this to me" uses the same automatic checks as `/claim`. Other wording may need manual review. Please avoid repeated commands. Deferred work and the shared screenshot thread #166 are excluded from automatic claims.

## Quick answers

On an open issue, post one standalone command in a new comment. Use `/help` for the list, `/setup` for local installation, `/test` for the test command, `/contribute` for the contribution guide, `/roadmap` for planned features, `/docs` for usage, or `/certificate` for recognition details. These commands return instructions and links. They do not run your code.

After seven quiet days, the bot may ask an assignee for an update once. It never removes an assignment for inactivity.

## Where to make a change

The runtime lives in `http_release_gate/`. Start with `cli.py` for decisions, `request.py` for input validation and `report.py` for the HTML report. The composite Action passes inputs through `tools/action_gate.py`. Examples and local HTTP fixtures live in `examples/` and `tests/`.

To record the optional lab walkthrough, install Playwright, Chromium and ffmpeg and run `python3 -m tools.record_walkthrough` from the repository root.

If you find the project useful, you can [star it on GitHub](https://github.com/ppsudipta/HTTP-Release-Gate). Stars are optional and never affect how we review contributions.
