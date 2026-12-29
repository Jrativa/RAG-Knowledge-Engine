# ADR 0024: Releases from tags with attested artifacts

## Status

Accepted

## Context

Version 0.1.0 is the first release that people install without a checkout:
three container images and a Python package. Operators need to know what
they run, pin it, and verify where it came from. Publishing must not depend
on long-lived registry or PyPI tokens, and a release should not be left
half published.

## Decision

- One `vMAJOR.MINOR.PATCH` tag releases everything. The backend, client,
  dashboard, and OpenAPI contract share the version, and
  `infra/release/check-version.sh` fails the release when any of them, or
  the dated changelog section, disagrees with the tag.
- The release workflow repeats `make check` and runs the production smoke
  test for both backend variants before it publishes anything.
- Images go to GHCR with the full version and the minor series as tags.
  There is no `latest` tag, so an upgrade is always a deliberate change.
  Images are built for `linux/amd64` and `linux/arm64` through QEMU, and
  carry BuildKit SBOM and maximal provenance attestations, plus GitHub
  build provenance attestations that `gh attestation verify` checks.
- The client is published to PyPI with trusted publishing: the workflow
  exchanges a short-lived OIDC token, so no PyPI token exists. The `pypi`
  GitHub environment can require a reviewer. The wheel and sdist also get
  GitHub build provenance.
- PyPI publishing waits for every image, and the GitHub release waits for
  PyPI. A failure before the images leaves nothing published.
- Third-party actions are pinned by commit SHA, as in the other workflows.

## Consequences

- Cutting a release is editing versions and the changelog, merging, and
  pushing a tag; [docs/releasing.md](../releasing.md) lists the steps and
  the one-time PyPI, environment, and tag protection setup.
- Building the `-models` image for arm64 under emulation is slow; the
  workflow allows two hours. Native arm64 runners can replace QEMU later.
- Image tags of a release can move if its `images` job is rerun.
  Operators who pin digests are unaffected.
- The client and the server release together even when only one changed.
  The client declares compatibility through the `/v1` contract, not
  through equal versions.
