# Releasing

A release publishes, from one tag:

| Artifact | Where |
| --- | --- |
| `knowledge-engine-backend:<version>` and `:<major>.<minor>` | `ghcr.io/jrativa/`, `linux/amd64` and `linux/arm64` |
| `knowledge-engine-backend:<version>-models` and `:<major>.<minor>-models` | the same |
| `knowledge-engine-web:<version>` and `:<major>.<minor>` | the same |
| `knowledge-engine-client` sdist and wheel | PyPI |
| Release notes and the client files | GitHub releases |

Images carry BuildKit SBOM and provenance attestations, and GitHub build
provenance attestations signed through Sigstore. The client files carry
GitHub build provenance. Nothing is tagged `latest`.

The [release workflow](../.github/workflows/release.yml) runs on a pushed
`vMAJOR.MINOR.PATCH` tag. It checks versions and runs `make check`, runs
the production smoke test with both backend variants, builds and pushes
the three images, then publishes the client to PyPI, and finally creates
the GitHub release. PyPI and the GitHub release happen only after every
image is pushed.

## One-time setup

1. **PyPI trusted publisher.** At
   [pypi.org/manage/account/publishing](https://pypi.org/manage/account/publishing/),
   add a pending publisher for the project `knowledge-engine-client` with
   owner `Jrativa`, repository `RAG-Knowledge-Engine`, workflow
   `release.yml`, and environment `pypi`. No API token is stored anywhere:
   the workflow exchanges a short-lived OIDC token.
2. **GitHub environment.** In the repository settings, create the `pypi`
   environment. Optionally require a reviewer and limit it to `v*` tags,
   so that publishing to PyPI needs a second approval.
3. **Tag protection.** Add a ruleset that lets only maintainers create
   `v*` tags.
4. **Package visibility.** After the first release, open each package under
   the account's GitHub Packages, link it to the repository, and make it
   public so anyone can pull without signing in.

## Cut a release

1. Choose the version under [Semantic Versioning](https://semver.org/).
   Before 1.0.0, a minor version can contain breaking changes to
   deployment or the client; `/v1` itself still only changes additively,
   as the [versioning policy](api/versioning.md) requires.
2. Set it in every artifact:
   - `version` in `apps/backend/pyproject.toml` and
     `clients/python/pyproject.toml`, then run `uvx uv@0.11.16 lock` in
     `apps/backend` and in `clients/python`;
   - `npm version <version> --no-git-tag-version` in `apps/web`;
   - `make openapi` to update the contract's `info.version`.
3. Move the `## [Unreleased]` entries in `CHANGELOG.md` under a new
   `## [<version>] - YYYY-MM-DD` heading dated on the release day, and
   update the comparison links at the bottom.
4. Check, then commit through a pull request as usual:

   ```sh
   bash infra/release/check-version.sh <version>
   make check web-check production-smoke
   ```

5. After the merge, tag the merge commit and push the tag:

   ```sh
   git tag --annotate v<version> --message "Knowledge Engine <version>"
   git push origin v<version>
   ```

6. Follow the **Release** workflow run. When it finishes, verify an image
   and the client:

   ```sh
   gh attestation verify oci://ghcr.io/jrativa/knowledge-engine-backend:<version> \
     --owner jrativa
   pip download --no-deps knowledge-engine-client==<version>
   gh attestation verify knowledge_engine_client-<version>-py3-none-any.whl \
     --owner jrativa
   ```

## When a release fails

- If a job fails before `images`, nothing was published. Fix the cause on
  `main`, delete the tag locally and on GitHub, and tag again.
- If images were pushed but PyPI failed, check the trusted publisher
  settings and rerun the failed jobs. Rerunning `images` rebuilds the same
  commit and moves the tags to the new digests.
- PyPI never accepts the same version twice. If a bad client reached PyPI,
  yank it there and release the next patch version.
