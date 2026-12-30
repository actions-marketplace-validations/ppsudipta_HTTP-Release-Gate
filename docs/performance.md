# Performance engineering

HTTP Release Gate is designed to minimize the cost of obtaining a dependable release decision. Speed and low resource use are objectives, while correctness, privacy and predictable behavior remain requirements.

## What to measure

| Area | Measurement |
| --- | --- |
| Cold CLI startup | Wall-clock time from invocation to a local, no-network command completing (for example `--version`). |
| Policy validation | End-to-end time to validate representative one-route and 20-endpoint policies offline, including startup. |
| Request execution | Wall time, attempts completed, concurrency bound and measured latency on a controlled loopback fixture. |
| Report generation | Time and output size for text, versioned JSON and HTML reports from identical measurements. |
| Resource use | Peak resident memory, Python allocation peaks (label the method separately), CPU time and published artifact sizes. |
| Planned historical replay and mutation testing | Per-run and aggregate time, peak memory, report size and bounded work; preserve results against a single-run reference. |

Initial engineering goals are low startup overhead, fast offline validation, bounded concurrency with no unintended requests or retries, and efficient report serialization. A sub-100 ms cold CLI startup and validation of a small policy are aspirational reference-runner targets, not measured results or universal guarantees. Establish a baseline before enforcing numerical speed budgets.

## Existing evidence-parsing measurement

The merged but unreleased parser optimization ([#136](https://github.com/ppsudipta/HTTP-Release-Gate/issues/136)) reports a synthetic 10,000-sample, 29.6 MiB k6 run taking 0.55 s and 3 MiB of traced Python allocation peak, compared with 0.74 s and 32.8 MiB before the change. This is the contributor's documented benchmark, not a universal or independently reproduced speed guarantee. See the [method and limits](policy-review.md#use-your-own-k6-data) and run `python tools/benchmark_evidence.py` from a source checkout. Startup and policy validation baselines remain tracked in [#135](https://github.com/ppsudipta/HTTP-Release-Gate/issues/135).

## Reproducibility

- Record the exact commit, Python version, operating system, CPU, memory and environment.
- Use the same synthetic loopback fixture, request counts, configured concurrency, response size and policy on both revisions.
- Run repeated trials with warm-up separated from measurement; publish the sample count, median and tail latency.
- Measure process-level time separately from API response latency. Use no-network commands for isolated CLI and validation measurements.
- Include both healthy and blocked cases. Verify request counts and decisions, not only speed. Run workloads within supported limits.
- Store sanitized aggregate measurements only; never include credentials, real payloads or internal hostnames.

## Optimization and regression review

Profile before changing the implementation. Prefer improvements that preserve existing behavior and avoid new runtime dependencies. Evaluate connection reuse, bounded parallelism, serialization and parsing changes with deterministic functional tests as well as performance measurements.

Use a dedicated, clearly described benchmark environment where feasible. Hosted CI timings may vary, so calibrate regression thresholds against a recorded baseline and investigate noisy results rather than treating a single slow run as definitive.

Publish actual measured results with their method and scope. Compare equivalent workloads and disclose important differences; avoid claiming a universal speedup or naming a fastest tool without supporting data.

For planned historical replay ([#157](https://github.com/ppsudipta/HTTP-Release-Gate/issues/157)) and policy mutation testing ([#159](https://github.com/ppsudipta/HTTP-Release-Gate/issues/159)), benchmark total work and enforce aggregate limits; individually valid inputs must not permit unbounded work. These features are not yet shipped.

See the [roadmap](../ROADMAP.md) for the broader engineering direction toward v2.0.
