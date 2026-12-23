# Maintainer notes

Release-time hygiene for whoever maintains a public dct fork or the upstream
repo. Contributor-facing rules live in [CONTRIBUTING.md](../CONTRIBUTING.md);
this page covers what must happen *before code becomes public*.

## OSS hygiene — anonymize while writing

Any identifier that ships in the repo — tests, docs, skill examples, README,
docstrings, CLI help text — is visible to every user of the tool. Never commit
author-specific data: real slugs from other private projects, personal brand
names, home-directory paths (anything under `/Users`, `/home` or
`C:\Users`), assistant session or artifact links, or version strings tied to
a private project's release cadence.

Write with anonymous placeholders from the first keystroke:

| Kind | Good | Bad |
|---|---|---|
| Slug | `proj-a`, `proj-b`, `mono`, `sub`, `myproj` | real slugs from other projects |
| Display name | `Project A`, `My Project`, `Example` | "SuperTool Pro", brand names |
| Path | `/tmp/proj-a`, `tmp_path` fixture | a path inside your home directory |
| Version | `1.0`, `1.1`, `0.1.0` (generic semver) | real private-project versions |
| Rename fixtures | `old-slug` → `new-slug`, name = `example.io` (keeps dot coverage) | ex-names with real brand |

### Enforcement

1. Think before typing — if it's a private name, swap it before the
   keystroke, not after during review.
2. Pre-commit check (manual — not yet automated): run a sniff regex over
   touched files before staging:

   ```bash
   rg -n '<private-slug-1>|<private-slug-2>|/Use[r]s/|/hom[e]/|C:\\\\Users|claude\.ai/code' \
      -- tests README.md AGENTS.md CONTRIBUTING.md docs dct/
   # commit messages are history too — session/artifact URLs must never land:
   git log --all --grep='claude\.ai/code' --oneline
   ```

   Swap the `<private-slug-*>` placeholders for your own private project
   slugs — the list is your registered projects (`list_projects`) minus the
   current one. The targets are the shipped surfaces: `AGENTS.md` is the
   project's only instruction file (there is no project `CLAUDE.md`), and
   `dct/` covers the packaged Claude and Codex integration assets. The
   bracketed letters keep the command from matching its own text, and the
   docs name the forbidden forms without a matching example, so no hit is
   the check describing itself. Every hit = swap to a neutral placeholder (`/tmp/proj-a`,
   `/path/to/…`) or justify it below. Empty output only means this regex
   found nothing — it is no proof that nothing private leaked (a slug you
   did not list, a name in a fixture).
3. Pre-release block (future): `/release` Step 0 runs the audit automatically
   and refuses to stamp if it finds leaks.

**Remember**: the working tree is only the tip — `git grep <pattern> <ref>`
audits a whole historical tree. Leaks that predate a cleanup live on in
history; a fresh-start initial commit is the reliable remedy before first
publication.

### Intentionally exempt

- `changelog.md` — shipped history; rewriting breaks chronology.
- Internal design history (`docs/superpowers/`) — kept out of the public repo
  entirely (gitignored), exempt by absence.
- Commit messages and tags already in git history.

If a leak lands in those: note it, move on. Only anonymize going forward.

**Why this matters**: a leaked private slug in a README example looks
unprofessional, leaks project-portfolio info, and forces every user to wonder
"what's this `xyz-tool` thing — do I need it?". Generic placeholders are also
better pedagogy — a reader parses `proj-a` as a role, not as a mystery.

## Accepting external contributions

Before merging, check the [sign-off and licensing checklist](../CONTRIBUTING.md#contribution-sign-off)
against the latest PR commits. Review the origin of imported material,
permissions, license compatibility and required notices. The DCO check
compares text and cannot verify identity or ownership. Inspect changes to
the check itself and apply the same review to patches you import directly.

Keep the PR link, original commit IDs and sign-offs, license notices and
the resulting merge or squash commit together in the project records.
Keep sensitive permission records private. Do not sign for another author.

## Releasing

The release flow (preview with the isolated version sync → stamp → changelog
section → version files → `release: vX.Y.Z` commit → tag → push, when a push
target was approved) is documented in
[docs/release-workflow.md](release-workflow.md); the `/release` skill runs it.

Pushing a `v*` tag triggers `.github/workflows/publish.yml` (PyPI trusted
publishing), whose lint job and Python test matrix must stay identical to
`ci.yml`'s `lint` and `test` jobs — a narrower matrix published 1.2.0 while CI
was red on 3.11. The PostgreSQL and SQLite floor lanes run in `ci.yml` only,
and `publish.yml` does not wait for them. A `/release` that pushes sends the
branch and the tag in one atomic push, so the publication would start before
CI on `main` has finished. Release dct itself in this order:

1. Run `/release` as a local release. If the screen offers a push, choose
   "Change something" and "Don't push — keep it on this computer" first; then
   choose "Release locally (no push)". The release commit and the tag now
   exist only in your checkout.
2. Push the branch without the tag:

   ```sh
   tag=vX.Y.Z
   git rev-parse "$tag^{commit}"
   git push --no-follow-tags origin "$tag^{commit}:refs/heads/main"
   ```

3. Wait for the CI run on `main` of exactly the commit printed above. Every
   job must be green, including the PostgreSQL and SQLite floor lanes; a green
   run of another commit does not count.
4. Push only the tag, which starts the publication:

   ```sh
   git push origin "refs/tags/$tag"
   ```

If CI is red, do not push the tag: nothing has reached PyPI yet. Fix `main`
and release the next version; dct never releases the same version twice.

### Publish the matching installer

Every release from 1.9.0 on must attach `install_dct.sh`: README and dctools.dev link to `releases/latest/download/install_dct.sh`, which returns 404 when the latest release lacks the file. Do not mark that release as a pre-release — GitHub never serves a pre-release or a draft as `latest`.

Use the source distribution from the successful PyPI publish job. Download its `dist` artifact, or download that version's source distribution from its PyPI project page. Generate the installer locally with Python 3.11+ from the DCT source checkout:

```sh
tag=vX.Y.Z
python -m scripts.build_installer "$tag" "dist/dctracker-${tag#v}.tar.gz" --output "dist/$tag/install_dct.sh"
sh -n "dist/$tag/install_dct.sh"
```

Use the actual tag for `vX.Y.Z`. The generator checks both PKG-INFO and pyproject.toml against the tag and gets the launcher from that same archive. The resulting standalone script installs the matching PyPI version on a fresh machine and preserves a compatible existing installation.

When the exact package is available on PyPI and the owner authorizes publication, attach the file to the GitHub release for the same tag, for example with `gh release upload "$tag" "dist/$tag/install_dct.sh"`. Publish the release with the asset attached so the README download instructions work immediately. A draft release can hold the asset until that point. The PyPI workflow does not create this GitHub release or upload its asset. Verify that the release is marked as latest and lists `install_dct.sh`, and that the download from the README link matches the locally generated file.

### Integration verification

Test installers and upgrades with temporary client homes. Mocking one legacy
Claude installer is insufficient once upgrade also detects Codex: every client
branch must be isolated from the developer's files. Run production `dct server`
wire tests with explicit temporary database/config paths. A working handshake
is separate from fresh-client skill acceptance.

Keep configuration symlinks attached to their targets, and refresh copied assets
only when their ownership inventory still matches. Probe each actual Python with the working directory and Python path overrides excluded. Keep user packages visible only to the current interpreter when its user site is enabled.

### Advertised numbers

Before /release, set the intended version explicitly. For example, to prepare
1.9.0 while pyproject.toml still says 1.8.1, run the following in the DCT checkout.

    python scripts/check_numbers.py --site /path/to/dc-tools --release-version 1.9.0 --fix
    python scripts/check_numbers.py --site /path/to/dc-tools --release-version 1.9.0

Review both diffs. The target applies only to current release labels. The
script still derives counts from the code and tests. Without an explicit
target, a pre-release fix can revert those labels to the previous version.
Include the DCT edits in the work commit before the release preview. Changes
to tracked files after the preview invalidate it.

After the local release commit, verify the labels against pyproject.toml
without overriding the version or rewriting files.

    python scripts/check_numbers.py --site /path/to/dc-tools

CI checks only the README. Keep website edits local until the matching
package and installer are available and deployment is approved.

Two tiers, by how fast each surface moves: **in-repo numbers are exact**,
because they are edited in the same commit that changes them; **published
numbers that churn are approximate** — they carry a `~`, are rounded down to
the nearest ten, and are accepted within 5%. A page deployed once per release
cannot hold an exact test count honestly: the count moved 938 → 948 within an
hour of one being pinned to it. `--fix` rewrites only the matched number, and
refuses to write anything when a pattern stops matching, so a redesigned page
fails loudly instead of passing on a technicality.
