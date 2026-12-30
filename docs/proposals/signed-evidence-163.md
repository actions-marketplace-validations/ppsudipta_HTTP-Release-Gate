# Proposal: signed evidence for a policy review (#163)

Status: the check described here is in `evaluate` and `review k6` ([how to use it](../policy-review.md#check-who-signed-the-manifest)). The signed synthetic manifest and an example workflow are still to come. A valid signature never authorizes a deployment.

## Use case and scope

A [manifest](../policy-review.md#tie-the-evidence-to-its-run) detects evidence of the wrong run. It cannot say who wrote it: anyone who can replace both files can make them match. A job that takes its evidence from an artifact store, another workflow or a person needs to know that a trusted job made it.

The first version covers `evaluate` and `review k6` with `--manifest`, made in GitHub Actions and signed as an [artifact attestation](https://docs.github.com/en/actions/concepts/security/artifact-attestations). Not in it: `review history`, other CI systems, long-lived signing keys, and signing itself, which stays in the workflow.

## What is signed

The trusted job attests **the manifest**, once k6 has ended and the manifest is written:

```yaml
permissions:
  id-token: write
  attestations: write
# ...
- uses: actions/attest@<commit SHA> # v4
  with:
    subject-path: checkout.manifest.json
```

The manifest already has the check, the count and the SHA-256 of the evidence. One signature over its bytes binds all three, and the evidence is hashed and compared as today. The file of the run stays private: only the digest of the manifest and the identity of the workflow are signed.

## Which verifier

No cryptography is written here. Three maintained tools were compared on 2026-12-30:

| | GitHub CLI (`gh attestation verify`) | cosign | sigstore (Python) |
| --- | --- | --- | --- |
| Version | 2.108.0 | 3.1.6 | 4.6.0 (read, not tried) |
| New for this package | nothing, a separate program | nothing, a separate program | 13 direct dependencies, Python 3.11 or newer (this package supports 3.10) |
| Works offline with supplied trust material | yes | yes | documented |
| Repository, workflow, commit | yes | yes | through its policies |
| **Run** | in its JSON output | no option, and the output is only `Verified OK` | from the certificate, in own code |
| Signatures of other CI systems or keys | no | yes | yes |

Proposed: **the GitHub CLI**, since it alone returns the signed identity, run included, as JSON. cosign is the way to other CI systems later.

`gh` and cosign were tried without a network, `gh` also without a token, on a release file of the GitHub CLI and its public attestation:

| Input | `gh` | cosign |
| --- | --- | --- |
| Matching file, workflow and trust root | 0 | 0 |
| One line added to the file | 1 | 1 |
| Another workflow expected | 1 | 1 |
| Another repository expected | 1 | not tried |
| Another commit expected | 1 | not tried |
| One bit of the signature changed | 1 | not tried |
| Bundle missing, or not a bundle | 1 | not tried |
| Trust root empty, or not given | 1 | not tried |

## Proposed interface

```sh
http-release-gate evaluate main.json --evidence checkout.ndjson \
  --manifest checkout.manifest.json --check checkout-smoke --count 20 \
  --attestation checkout.sigstore.jsonl --trusted-root trusted_root.jsonl \
  --producer producer.yml --producer-run 4711
```

`producer.yml` says who may sign. It comes from a trusted revision, like the base policy:

```yaml
version: 1
repository: example/shop
repository-id: 1001
workflow: .github/workflows/load-test.yml
ref: refs/heads/main
```

- **All or nothing:** `--attestation`, `--trusted-root` and `--producer` belong together and need `--manifest`. With one of them missing, the command exits 2. Without all three, nothing changes for those who use unsigned manifests.
- **Required means required:** a job that wants signed evidence passes the three options. They are in its trusted workflow, so a pull request cannot leave them out.
- `--producer-run` and `--producer-revision` are optional. Without them the output says that the run or the commit was not checked.

### Order of the checks

1. Read each file once, with its limit, and work on these bytes only.
2. Call `gh attestation verify` on the manifest with `--bundle`, `--custom-trusted-root`, `--repo`, `--signer-workflow`, `--source-ref`, `--deny-self-hosted-runners` and `--format json`. There is no shell, the arguments are checked before, and tokens are removed from its environment.
3. Compare the certificate in its output:

   | Field | With |
   | --- | --- |
   | `sourceRepositoryIdentifier` | `repository-id`. A name can be given up and taken by somebody else, and an offline check [cannot see that](https://docs.github.com/en/actions/how-tos/secure-your-work/use-artifact-attestations/verify-attestations-offline) |
   | `runInvocationURI` | `--producer-run`, any attempt of it |
   | `sourceRepositoryDigest` | `--producer-revision` |

   One attestation has to match in all fields. Two that match in one field each are not enough.
4. Compare the manifest with `--check`, `--count` and the evidence, as today.
5. Only then apply a rule.

The `predicate` of the attestation is never used: a workflow writes it itself. Only the certificate and the time stamps come from outside the workflow.

Any failure of steps 1 to 4 exits 2, also when `gh` is missing, too old, or needs more than 30 seconds. It is no BLOCK, since no evidence was evaluated. The message names the step, and never repeats the output of `gh`.

Limits: 1 MiB for the attestation, 256 KiB for the trust root, 4 KiB for `producer.yml`, 4 MiB for the output of `gh`.

## Trust material

`gh attestation trusted-root` writes the trust root. The maintainer of the job does that, reviews the change and keeps the file in the trusted revision. The command never downloads one, and a pull request cannot supply one.

- Evidence that was signed before the file was made keeps verifying. After a rotation of the keys, which GitHub expects a few times a year, new evidence fails until the file is renewed. That is the safe side.
- A key that was revoked since the file was made is not noticed offline.

## What a valid signature says

| It says | It does not say |
| --- | --- |
| This manifest was signed in this workflow of this repository, in this run and commit | That the workflow measured the right service, or that k6 was set up well |
| It has not changed since | That the run is recent. Name the run with `--producer-run` |
| | That somebody approved the release |

- **Everyone who can change that workflow on the named ref** can sign. Protect the branch, and let the job run no code of a pull request between the test and the signature.
- **Public repositories** sign with the public Sigstore instance. The name of the repository, the workflow, the commit and the digest of the manifest go into a public log for good. The evidence does not.
- **Private repositories** need [GitHub Enterprise Cloud](https://github.com/actions/attest#readme) for attestations.

The result gets a separate field `provenance` beside the check: `NOT_REQUESTED` or `VERIFIED` with repository ID, workflow, run, commit and what was not checked. The decision stays PASS or BLOCK, and `audit` can copy the field as verified once it repeats the check.

## Acceptance cases

| Input | Exit |
| --- | --- |
| Signed manifest, matching evidence, policy holds | 0 |
| The same, policy does not hold | 1 |
| No option for signatures, manifest as today | as today |
| Evidence altered | 2 |
| Manifest altered, with evidence that matches it | 2 |
| Signed by another workflow, ref or repository, or by a repository with the same name and another ID | 2 |
| Another check in a validly signed manifest | 2 |
| Another run or commit | 2 |
| Two attestations, one with the right run and one with the right commit | 2 |
| Signature changed, attestation missing, empty or too large | 2 |
| Another trust root | 2 |
| `gh` missing, failing, too slow, or with output that is no JSON | 2 |

- **Unit tests** put a small stand-in for `gh` on the path that returns recorded output. They cover the rules of this package without a signature.
- **One CI job** uses the real `gh`, without network, on a synthetic manifest that a workflow of this repository signed once, and on altered copies. The manifest, its attestation and the trust root are public files. No private key exists to store, since the signing key lives only for the signature.
- Each failure also looks for a planted string from the evidence, the bundle and the environment in both outputs.

## Steps

1. The signed synthetic manifest and its workflow. This needs a run in this repository.
2. `producer.yml`, the three options and the tests above for `evaluate`, then `review k6`.
3. Documentation with a complete example workflow.

## Questions to settle

1. **Verifier:** is a separate program that the job installs and pins acceptable, as proposed, or do you want a Python extra such as `http-release-gate[signed]`?
2. **Run:** should `--producer-run` be required? It is the only protection against an old run with a valid signature, but the caller has to know the run.
3. **Self-hosted runners:** the proposal refuses them, since others may share the machine. Should `producer.yml` be able to allow them?
