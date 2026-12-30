# Security policy

## Report privately

[Report a vulnerability to the maintainers](https://github.com/ppsudipta/HTTP-Release-Gate/security/advisories/new). Please keep sensitive details out of public issues and pull requests.

Include the affected version or commit, installation method, expected and observed behavior, impact and a minimal reproduction using a local fixture. Remove tokens, private URLs, real payloads and identifying logs. If a credential was exposed, revoke it immediately at the issuer.

Fixes target the latest release line. Include the exact tag when reporting an older package or container. Maintainers will assess impact privately and coordinate a fix and disclosure with the reporter.

## Running checks safely

- Treat the service under test, its configuration and its build scripts as code you need to trust. Loopback does not make an unreviewed application safe to receive secrets.
- Run fork tests on disposable runners without production credentials. Review every new commit before approving its workflow, especially changes to workflows, composite actions, build scripts and dependencies.
- Use synthetic data and short-lived test credentials. Review field names in shape files and labels in reports before sharing artifacts.
- For sensitive pipelines, pin the Action to a reviewed full commit SHA. Verify distribution checksums against the release you selected.

## Policy and evidence trust

- Use a separately pinned trusted CLI revision, trusted base policy and proposed policy files treated as data. Do not grant release secrets to contributor workflows.
- Keep raw k6 artifacts private; tags and URLs can contain identifying or sensitive information. A manifest checksum detects mismatched bytes, not authenticity. Obtain check identity and evidence from a trusted CI run, not from a pull request.
- Future guardrails, exceptions, audit records and signed-evidence verification are [roadmap proposals](ROADMAP.md#planned-feature-backlog), not current security controls. Design optional provenance verification around independent trust and maintained verifiers, never custom cryptography. Report trust limitations and fail closed on invalid inputs.
- A review result, including no relaxation found, never approves deployment. Report suspected vulnerabilities privately rather than posting sensitive evidence in the community examples issue.

## Release review

Check the source revision, tests and artifact checksums before publication. Keep publishing credentials in their designated environments. Protect changes to those workflows and rotate credentials at the issuer if compromise is suspected.
