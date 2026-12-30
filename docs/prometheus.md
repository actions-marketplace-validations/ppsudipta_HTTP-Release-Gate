# View release checks in Grafana

This integration exports one Prometheus text snapshot per run. Use it on a persistent runner with [node_exporter's textfile collector](https://github.com/prometheus/node_exporter#textfile-collector) enabled and scraped by Prometheus. An ephemeral GitHub runner will disappear after the job. Use the built-in job summary there.

Inspect a snapshot. The p95 work duration is exported in seconds as `release_check_p95_seconds`. Setting a budget adds `release_check_max_p95_seconds`.

```sh
python3 -m http_release_gate --demo healthy --max-p95-ms 350 --format prometheus
```

For a real build set `TEXTFILE_DIR` to your configured collector directory. Run this from the repository root. The shell publishes a complete snapshot even on a blocked build. It preserves the gate's exit status. Use a dedicated collector target for each service.

```bash
set -eu
: "${TEXTFILE_DIR:?Set your collector directory}"
tmp=$(mktemp "$TEXTFILE_DIR/release_check.XXXXXX")
trap 'rm -f "$tmp"' EXIT
status=0
python3 -m http_release_gate --baseline-port 8000 --port 8001 \
  --ready /health --work /api/products --require-key products --max-p95-ms 350 \
  --format prometheus > "$tmp" || status=$?
if [ "$status" -le 1 ] && grep -q '^release_check_timestamp_seconds ' "$tmp"; then
  chmod 644 "$tmp"
  mv "$tmp" "$TEXTFILE_DIR/release_check.prom"
else
  exit 2
fi
exit "$status"
```

Import [grafana.json](../monitoring/grafana.json) into Grafana. Select the Prometheus data source and instance in the dashboard. Check that your Prometheus query returns one series for `release_check_passed` per instance. The baseline only appears for comparison runs. A missing workload sample is exported as NaN.

The graph shows snapshots as scraped, so it can miss checks that overwrite one another between scrapes. A last-known pass can be stale. Check the age with `time() - release_check_timestamp_seconds` and set a freshness policy suitable for your release frequency. Use CI reports for individual release history. The checker never connects to Grafana or Prometheus itself.

## Check a YAML suite

A suite exports one snapshot with an overall decision and three gauges for each endpoint. Publish it with the script above, with the gate's own command replaced.

```sh
python3 -m http_release_gate --config gate.yml --format prometheus
```

| Metric | Unit | Meaning |
| --- | --- | --- |
| `release_check_passed` | 0 or 1 | The overall decision. An alert on this metric covers single checks and suites. |
| `release_check_endpoint_passed{endpoint="N"}` | 0 or 1 | The decision for one endpoint |
| `release_check_endpoint_success_ratio{endpoint="N"}` | 0 to 1 | Fraction of its requests that passed |
| `release_check_endpoint_p95_seconds{endpoint="N"}` | Seconds | Its nearest-rank p95 |
| `release_check_timestamp_seconds` | Seconds | Unix time when the check finished |

`N` is the position in the policy, from 1 to 20. It is the only label: routes, query strings, endpoint names, expected values and failure messages stay out. This query shows the endpoints that block, for the instance `build-runner:9100`:

```promql
release_check_endpoint_passed{instance="build-runner:9100"} == 0
```

A position means another route once the policy is reordered. Add new endpoints at the end, and read a graph over time only as far back as the last change of the order. A table of the current values is always right for the current policy. `release_check_ready` is there only for a policy with a [readiness section](usage.md#wait-for-startup-once): when it is 0, the ratio and the p95 of each endpoint are NaN. The other metrics of a single check are absent.

## Compatibility

For single-route checks the readiness gauge is NaN because the probe was skipped. Existing metric names keep the `release_check_` prefix for compatibility.
