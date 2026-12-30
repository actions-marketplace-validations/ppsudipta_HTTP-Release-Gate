# HTTP Release Gate dashboard

Follow the [Prometheus setup guide](../docs/prometheus.md) to publish a snapshot and import [grafana.json](grafana.json).

The panel **p95 and its limit** shows a slow build even when every request passed. The dashed line is the limit of `--max-p95-ms`. A check without a limit exports none, so only the measured p95 is drawn.

## Check a change of the dashboard

[example](example/) has two synthetic snapshots of the same slow build, with a p95 of 412 ms and a success rate of 100%. [limit.prom](example/limit.prom) has a limit of 350 ms and is blocked. [no-limit.prom](example/no-limit.prom) has none and passes. This shows them in a local Grafana, with nothing to sign in to or import:

```sh
docker compose -f monitoring/example/compose.yml up
```

After about a minute, open the dashboard for each target. The links show the last 5 minutes.

| Target | Panel |
| --- | --- |
| [limit](http://localhost:3000/d/release-check-ci?var-target=limit&from=now-5m&to=now) | 412 ms, above a dashed line at 350 ms |
| [no-limit](http://localhost:3000/d/release-check-ci?var-target=no-limit&from=now-5m&to=now) | 412 ms alone, and no line at zero |

![The panel with a measured p95 of 412 ms above its dashed limit of 350 ms](p95-limit.png)

In CI, `tools/verify_release.sh` checks that one panel has both queries. It does not start Grafana.
