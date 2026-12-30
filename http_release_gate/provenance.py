"""Check who signed the manifest of the evidence, with the GitHub CLI. A valid signature approves nothing."""

import os
import re
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from http_release_gate.review import Unproven, decode, require

MAX_ATTESTATION, MAX_ROOT, MAX_PRODUCER, MAX_OUTPUT = 1024**2, 256 * 1024, 4096, 4 * 1024**2
SECONDS = 30
ISSUER = "https://token.actions.githubusercontent.com"
FIELDS = {
    "repository": r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}",
    "workflow": r"\.github/workflows/[A-Za-z0-9._-]{1,100}\.ya?ml",
    "ref": r"refs/(heads|tags)/[A-Za-z0-9._/-]{1,200}",
}


def bounded(path, limit):
    with open(path, "rb") as f:
        raw = f.read(limit + 1)
    require(0 < len(raw) <= limit)
    return raw


def read_producer(path):
    """Who may sign. The file has to come from a trusted revision, like the base policy."""
    from http_release_gate.suite import read_yaml

    m = read_yaml(str(path), limit=MAX_PRODUCER)
    require(type(m) is dict and set(m) == {"version", "repository-id", *FIELDS})
    require(type(m["version"]) is int and m["version"] == 1)
    require(type(m["repository-id"]) is int and m["repository-id"] > 0)
    require(all(type(m[name]) is str and re.fullmatch(form, m[name]) for name, form in FIELDS.items()))
    return m


def attestations(manifest, attestation, root, producer, suffix):
    """What `gh` read from the certificates, once it accepted the signature. It works on these bytes only."""
    gh = shutil.which("gh")
    if gh is None:
        raise Unproven("the GitHub CLI (gh) that verifies the signature was not found")
    with TemporaryDirectory() as folder:
        files = {"manifest.json": manifest, "attestation" + suffix: attestation, "root.jsonl": root}
        subject, bundle, trusted = (str(Path(folder, name)) for name in files)
        for name, raw in files.items():
            Path(folder, name).write_bytes(raw)
        # No token and no setting of the caller. Windows needs SYSTEMROOT to start a program.
        env = {name: os.environ[name] for name in ("PATH", "SYSTEMROOT") if name in os.environ}
        env |= {name: folder for name in ("HOME", "GH_CONFIG_DIR", "TMPDIR", "TEMP", "TMP", "LOCALAPPDATA")}
        env |= {"GH_NO_UPDATE_NOTIFIER": "1", "GH_PROMPT_DISABLED": "1"}
        command = [gh, "attestation", "verify", subject, "--bundle", bundle, "--custom-trusted-root", trusted]
        command += ["--repo", producer["repository"], "--source-ref", producer["ref"]]
        command += ["--signer-workflow", f"{producer['repository']}/{producer['workflow']}"]
        command += ["--deny-self-hosted-runners", "--format", "json"]
        with open(Path(folder, "output"), "w+b") as output:
            try:
                subprocess.run(
                    command,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=output,
                    stderr=subprocess.DEVNULL,
                    timeout=SECONDS,
                    check=True,
                )
            except (OSError, subprocess.SubprocessError):
                raise Unproven("gh did not accept the signature of the manifest") from None
            output.seek(0)
            raw = output.read(MAX_OUTPUT + 1)
    try:
        require(len(raw) <= MAX_OUTPUT)
        rows = decode(b'{"rows": ' + raw + b"}")["rows"]
        require(type(rows) is list)
        return [row["verificationResult"]["signature"]["certificate"] for row in rows]
    except (ValueError, TypeError, KeyError, RecursionError):
        raise Unproven("gh gave an unknown answer about the signature of the manifest") from None


def verify(manifest, args):
    """The identity that signed these bytes. One certificate has to match in every field."""
    suffix = args.attestation.suffix
    require(suffix in (".json", ".jsonl"))  # gh reads the format from the name
    require(args.producer_run is None or re.fullmatch(r"[1-9][0-9]{0,19}", args.producer_run))
    require(args.producer_revision is None or re.fullmatch(r"[0-9a-f]{40}", args.producer_revision))
    producer = read_producer(args.producer)
    files = bounded(args.attestation, MAX_ATTESTATION), bounded(args.trusted_root, MAX_ROOT)
    home = f"https://github.com/{producer['repository']}"
    expected = {
        "issuer": ISSUER,
        "runnerEnvironment": "github-hosted",
        "sourceRepositoryURI": home,
        "sourceRepositoryIdentifier": str(producer["repository-id"]),
        "sourceRepositoryRef": producer["ref"],
        "buildSignerURI": f"{home}/{producer['workflow']}@{producer['ref']}",
    }
    if args.producer_revision is not None:
        expected["sourceRepositoryDigest"] = args.producer_revision
    for certificate in attestations(manifest, *files, producer, suffix):
        if type(certificate) is not dict or any(certificate.get(k) != v for k, v in expected.items()):
            continue
        uri = str(certificate.get("runInvocationURI"))
        run = re.fullmatch(re.escape(home) + r"/actions/runs/([0-9]+)/attempts/[0-9]+", uri)
        revision = str(certificate.get("sourceRepositoryDigest"))
        if run is None or not re.fullmatch(r"[0-9a-f]{40}", revision) or args.producer_run not in (None, run[1]):
            continue
        given = {"run": args.producer_run, "revision": args.producer_revision}
        return {
            "status": "VERIFIED",
            **{name: producer[name] for name in FIELDS},
            "repository_id": producer["repository-id"],
            "run": run[1],
            "revision": revision,
            "not_checked": [name for name, value in given.items() if value is None],
        }
    raise Unproven("the manifest was signed by another repository, workflow, ref, run or commit")
