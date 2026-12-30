"""Measure how long the k6 evidence reader takes, and how much memory, at its documented limits.

    python tools/benchmark_evidence.py [--samples 10000] [--tags 9] [--trials 9]

The file is synthetic and the same on every run. Nothing is requested over the network.
"""

import argparse
import json
import platform
import statistics
import subprocess
import sys
import tempfile
import time
import tracemalloc
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from http_release_gate import review

OTHER = ("blocked", "connecting", "sending", "waiting", "receiving", "tls_handshaking")
START = datetime(2026, 1, 2, tzinfo=timezone.utc)
POLICY = {"thresholds": {review.DURATION: ["p(95)<=250", "p(99)<=400"], review.FAILED: ["rate<0.05"]}}


def record(kind, metric, data):
    return json.dumps({"type": kind, "metric": metric, "data": data}, separators=(",", ":")) + "\n"


def evidence(samples, tags):
    """Yield the lines of a valid run: two metrics that count and six that the reader passes over."""
    for metric, kind in review.POINTS.items():
        yield record("Metric", metric, {"name": metric, "type": kind, "contains": "default", "thresholds": []})
    labels = {f"tag{i}": "x" * 20 for i in range(tags)}
    for i in range(samples):
        stamp = (START + timedelta(milliseconds=7 * i)).isoformat(timespec="microseconds")
        # One request in 100 is slow, one in 50 fails.
        values = {review.DURATION: 300.5 if i % 100 == 99 else 100 + i % 50, review.FAILED: int(i % 50 == 49)}
        for metric in (*review.POINTS, *(f"http_req_{name}" for name in OTHER)):
            yield record("Point", metric, {"time": stamp, "value": values.get(metric, 1.5), "tags": labels})


def measure(call, trials):
    """Seconds of each trial, and the peak in bytes of one more: tracing memory slows a trial down."""
    seconds = []
    for _ in range(trials):
        start = time.perf_counter()
        call()
        seconds.append(time.perf_counter() - start)
    tracemalloc.start()
    try:
        call()
        return seconds, tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--samples", type=int, default=10000)
    p.add_argument("--tags", type=int, default=9, help="tags on each point; they decide the size of the file")
    p.add_argument("--trials", type=int, default=9)
    args = p.parse_args(argv)
    revision = subprocess.run(
        ["git", "-C", str(ROOT), "describe", "--always", "--dirty"], capture_output=True, text=True, check=False
    )
    with tempfile.TemporaryDirectory() as folder:
        file = Path(folder, "evidence.ndjson")
        file.write_text("".join(evidence(args.samples, args.tags)), encoding="utf-8")
        size = file.stat().st_size / 2**20
        values, failed, _ = review.observations(file, args.samples)
        policy = review.k6(POLICY, args.samples)
        parts = {
            "parse": measure(lambda: review.observations(file, args.samples), args.trials),
            "evaluate": measure(lambda: review.verdict(policy, sorted(values), failed), args.trials),
        }
    print(f"{platform.python_implementation()} {platform.python_version()} on {platform.system()} {platform.machine()}")
    print(f"revision {revision.stdout.strip() or 'unknown'}")
    print(f"{args.samples} samples, {args.tags} tags, {size:.1f} MiB")
    for name, (seconds, peak) in parts.items():
        trials = " ".join(f"{value:.4f}" for value in seconds)
        print(f"{name:8} median {statistics.median(seconds):.4f} s, peak {peak / 2**20:.1f} MiB | trials: {trials}")


if __name__ == "__main__":
    main()
