"""Assert decisions from the actual kubectl wrapper against the disposable CI pod."""
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NAMESPACE = "release-check-ci"
# The identity of examples/kubernetes/check-role.yaml, not the cluster's admin.
CONTEXT = "http-release-gate"
DENIED = [
    "get deployments",
    "get secrets",
    "get nodes",
    "get pods --namespace=kube-system",
    "logs deployment/products",
    "exec deployment/products -- true",
    "scale deployment/products --replicas=2",
    "delete deployment/products",
    "create token http-release-gate",
]


def check_denied():
    for operation in DENIED:
        command = ["kubectl", f"--context={CONTEXT}", f"--namespace={NAMESPACE}", *operation.split()]
        attempt = subprocess.run(command, capture_output=True, text=True, timeout=60, check=False)
        if attempt.returncode == 0 or "forbidden" not in attempt.stderr.lower():
            raise RuntimeError(f"kubectl {operation} was not denied. {attempt.stdout}{attempt.stderr}")
        print(f"Denied: kubectl {operation}", flush=True)


def main():
    evidence = ROOT / "evidence" / "kind"
    evidence.mkdir(parents=True, exist_ok=True)
    rows = ["### Kubernetes HTTP gate", "",
            "One pod on a disposable kind cluster. All three readiness checks must pass.", "",
            "| Route | Valid | p95 (ms) | Decision |",
            "| --- | ---: | ---: | --- |"]
    for route, code, outcome, slow in [("work", 0, "ok", False), ("slow", 1, "ok", True),
                                       ("login", 1, "invalid_json", False)]:
        command = [sys.executable, str(ROOT / "examples" / "check_deployment.py"),
                   "--context", CONTEXT, "--namespace", NAMESPACE,
                   "--deployment", "products", "--container-port", "18887",
                   "--ready", "/ready", "--work", "/" + route, "--require-key", "products",
                   "--max-p95-ms", "250"]
        attempt = subprocess.run(command, stdout=subprocess.PIPE, text=True, timeout=190, check=False)
        if attempt.returncode != code:
            raise RuntimeError(f"{route} returned {attempt.returncode}, expected {code}. {attempt.stdout}")
        report = json.loads(attempt.stdout)
        expected = "pass" if code == 0 else "block"
        if (report["ready"] != "ok" or report["samples"] != 20 or
                report["outcomes"] != {outcome: 20} or report["decision"] != expected or
                report["max_p95_ms"] != 250 or report["latency_exceeded"] != slow):
            raise RuntimeError(f"Unexpected {route} report {report}")
        (evidence / f"{route}.json").write_text(attempt.stdout, encoding="utf-8")
        rows.append(f"| /{route} | {report['outcomes'].get('ok', 0)}/20 | "
                    f"{report['p95_ms']:.2f} | {expected.upper()} |")
        print(rows[-1], report["explanation"], flush=True)
    check_denied()
    rows += ["", f"All of it ran with `examples/kubernetes/check-role.yaml`, which denied {len(DENIED)} other operations."]
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as output:
        print("\n".join(rows), file=output)


if __name__ == "__main__":
    main()
