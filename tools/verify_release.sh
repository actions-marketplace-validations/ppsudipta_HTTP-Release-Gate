#!/usr/bin/env bash
set -eu
mkdir -p evidence
python3 tools/build_zipapp.py
cp dist/release-check.pyz evidence/
cp monitoring/grafana.json evidence/
python3 -I -S evidence/release-check.pyz --demo healthy --format json > evidence/healthy.json
result=0
python3 -I -S evidence/release-check.pyz --demo drift --html evidence/comparison.html --format json > evidence/comparison.json || result=$?
test "$result" = 1
python3 - <<'PY'
import json
from pathlib import Path
data = json.loads(Path('evidence/comparison.json').read_text())
assert data["decision"] == "block" and data["reason"] == "drop"
assert data["baseline"]["success_pct"] == 100 and data["success_pct"] == 95
assert data["failures"] == [{"request": 9, "outcome": "http_503"}]
panels = json.loads(Path("evidence/grafana.json").read_text())["panels"]
p95 = {'release_check_p95_seconds{instance="$target"}', 'release_check_max_p95_seconds{instance="$target"}'}
assert any(p95 == {target["expr"] for target in panel["targets"]} for panel in panels), "no panel shows p95 and its limit"
PY
python3 evidence/release-check.pyz --demo drift --max-drop-pp 5 --max-p95-ms 1000 --format prometheus > "$RUNNER_TEMP/snapshot.prom"
docker run -i --rm --network none --entrypoint /bin/promtool prom/prometheus:v3.17.0 check metrics < "$RUNNER_TEMP/snapshot.prom"
google-chrome --headless --no-sandbox --disable-gpu --hide-scrollbars --window-size=920,930 \
  --screenshot="$PWD/evidence/preview.png" "file://$PWD/evidence/comparison.html"
test -s evidence/preview.png
