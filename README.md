# jonisb Kodi Add-on Repository

Kodi add-on repository (`repository.jonisb`) targeting Kodi 19 (Matrix) through Kodi 22 (Piers).

## How Hosting Works

Git holds the text indexes (`addons.xml`, `addons.xml.md5`, and `feeds/*.xml` and their `.md5` files) alongside source, configuration, and docs. Kodi downloads add-on ZIPs directly from each add-on's GitHub Releases. `addons.xml.md5` is a feed change detector, separate from the ZIP's SHA-256 checksum.

- **Relative `<path>` override:** Kodi's default path `<datadir>/<addon-id>/<addon-id>-<version>.zip` does not match `v<version>` release tags. Instead, `tools/build_repo.py` points `<datadir>` at `https://github.com/<owner>/<repo>/releases/download/` and injects `<path><tag>/<addon-id>-<version>.zip</path>` into each feed entry's `xbmc.addon.metadata` extension (Kodi joins `datadir` + `<path>`).
- **One `<dir>` per origin (multi-origin capable):** each GitHub Releases origin gets its own `<dir>` block and per-origin index (`feeds/<owner>-<repo>.xml` + `.md5`) so Kodi associates every entry only with its own `<datadir>`. The generator and its tests support any number of origins, but this repository currently publishes exactly one add-on from one origin (`jonisb/Kodi_addons`), so `repository.jonisb/addon.xml` has a single `<dir>` and `feeds/` holds only `feeds/jonisb-Kodi_addons.xml` and its `.md5`. Including the GitHub owner in the slug prevents collisions if two owners publish repositories with the same name while keeping filenames readable, predictable, and stable across runs. Any character outside `[A-Za-z0-9._-]` is replaced with `_`, consecutive dots are collapsed, leading/trailing dots are stripped, and case-insensitive filename collisions are rejected. The root `addons.xml` and `addons.xml.md5` aggregate all verified entries with their relative `<path>` elements for inspection; `repository.jonisb/addon.xml` points each `<dir>` at its own origin feed.
- **Repository add-on installer:** Run `python3 tools/build_repo.py --build-installer` to build the local `repository.jonisb-<version>.zip` and `.sha256` sidecar, without network access. These are ignored by `.gitignore`. Kodi can self-update the addon after the release and feed are published.
- **SHA-256 sidecar requirement (`<hashes>sha256</hashes>`):** GitHub Releases does not send a `content-sha256` header, so Kodi falls back to fetching `<zip-url>.sha256` (e.g. `.../v0.0.1/repository.jonisb-0.0.1.zip.sha256`). Kodi truncates the response at the first space or `\n` and expects a 64-character lowercase hex SHA-256 digest (`<hex>`, `<hex>\n`, or standard `sha256sum` output `<hex>  <zip-name>\n`). Every add-on in `tools/sources.json` must publish that sidecar next to its ZIP.
- **`tools/build_repo.py` verifies sidecars:** It downloads each release ZIP in memory, fetches `<zip-url>.sha256`, and verifies the digest matches the ZIP bytes before writing any index. If an asset is missing or a digest is mismatched, the build fails without advertising an unverified release.
- **Artwork caveat:** With a relative `<path>`, Kodi resolves relative `<assets>` under the equivalent directory in `<artdir>` (which defaults to `<datadir>`). For example, host a release at `<artdir>/v0.0.2/<icon-or-other-asset>`, not just `<artdir>/<icon-or-other-asset>`. An add-on whose released `addon.xml` declares no `<assets>` is unaffected. For an add-on that does ship artwork, set `"artdir": "https://.../"` on its `tools/sources.json` entry; this URL applies to the whole origin's `<dir>`.

## Automated release & index flow

This repository is self-maintaining via two GitHub Actions workflows: [`.github/workflows/prepare.yml`](.github/workflows/prepare.yml) and [`.github/workflows/release.yml`](.github/workflows/release.yml).

### Adding or updating routing (`tools/sources.json` push to `master`)

When you edit `tools/sources.json` (or `repository.jonisb/addon.xml`) and push to `master`, no manual tagging is needed:

1. **`prepare.yml`** runs `python3 tools/build_repo.py --prepare-manifest`.
   - If routing is unchanged, the job exits cleanly with no commit, no tag, and no release (idempotent no-op).
   - If routing changed (for example, a new GitHub Releases origin or `artdir` was added), `--prepare-manifest` rewrites the `<dir>` blocks in `repository.jonisb/addon.xml` and bumps its patch version (`0.0.1` → `0.0.2`).
2. **`prepare.yml`** commits only `repository.jonisb/addon.xml` to `master`, creates tag `v<version>` on that commit, pushes `master` first and then the tag, and invokes `release.yml` via `workflow_call`.
3. **`release.yml` (`release` job)** checks out the tagged commit, builds `repository.jonisb-<version>.zip` and its `.sha256` sidecar, and publishes both to GitHub Releases.
4. **`release.yml` (`publish-indexes` job)** downloads and verifies every configured add-on's release ZIP and `.sha256` sidecar (up to 5 attempts with backoff for release propagation), then commits and pushes **only** index files (`feeds/*.xml`, `feeds/*.xml.md5`, `addons.xml`, `addons.xml.md5`) to `master`. It skips the commit if indexes are unchanged and refuses to push if `master` advanced unexpectedly.

### Manual tag releases (metadata-only bumps)

If you bump `repository.jonisb/addon.xml` manually without changing routing, push a matching `v<version>` tag from the `master` tip:

```bash
git tag v0.0.2
git push origin v0.0.2
```

`release.yml` triggers directly on `push: tags: ['v*']` and runs the same `release` → `publish-indexes` pipeline.

### Plugin release notifications (`repository_dispatch`)

When a plugin repository (such as `jonisb/MFK`) publishes a new release, its workflow can POST a `repository_dispatch` event to `jonisb/Kodi_addons`:

- **Endpoint:** `POST https://api.github.com/repos/jonisb/Kodi_addons/dispatches`
- **Event type:** `addon-released`
- **Payload (optional):** `{"addon": "<addon-id>", "version": "<version>", "tag": "v<version>"}`
- **Required secret in the plugin repo:** `REPO_DISPATCH_TOKEN` — a Personal Access Token with write access to `jonisb/Kodi_addons` (classic PAT with `repo` scope, or fine-grained PAT with **Contents: Read and write** on `jonisb/Kodi_addons`). GitHub's default `GITHUB_TOKEN` cannot dispatch events across repositories.

On `addon-released`, `release.yml` skips the `release` job and runs only `publish-indexes` against `master`. If the dispatched add-on is not configured in `tools/sources.json`, or if routing changed without a repo-addon release, `publish-indexes` fails fast with an error telling you to update `tools/sources.json` on `master` first.

### Loop prevention

Both workflows have explicit, layered loop guards:

- **`prepare.yml`** runs only on pushes to `master` touching `tools/sources.json` or `repository.jonisb/addon.xml`, AND its `prepare` job requires `github.actor != 'github-actions[bot]'` and rejects commit messages starting with `Prepare repository routing` or `Publish Kodi indexes`.
- **`release.yml`** requires `github.actor != 'github-actions[bot]'` on `push` events, so a bot-pushed tag never double-triggers the tag workflow (it runs once via `workflow_call` from `prepare.yml`).
- All bot commits and tags in this repo use `GITHUB_TOKEN`, which GitHub Actions also suppresses from triggering `on: push` workflows. Direct pushes by `GITHUB_TOKEN` must be allowed on `master`.

## Installing in Kodi

1. After the release workflow succeeds, download `repository.jonisb-<version>.zip` from [this repo's Releases](https://github.com/jonisb/Kodi_addons/releases).
2. In Kodi, enable **Settings → System → Add-ons → Unknown sources**.
3. Go to **Add-ons → Install from zip file** and select the downloaded ZIP. This is a one-time manual bootstrap; Kodi can get subsequent repository-addon versions from its feed.
4. Go to **Add-ons → Install from repository → jonisb Kodi Add-on Repository** to install add-ons.

## Adding another addon

Adding any add-on requires two things:

1. A `tools/sources.json` entry with its `url_template` (`https://github.com/<owner>/<repo>/releases/download/v{version}/<addon-id>-{version}.zip`) and, for an add-on **not yet in the index**, an initial `version` (optional `artdir` applies to the entire origin). See below — `version` is required on first add, and optional afterwards.
2. That add-on's release publishing `<addon-id>-<version>.zip` **and** its `.sha256` sidecar — `tools/build_repo.py` verifies both before writing any index and fails loudly otherwise.

### Add-on from a NEW origin (e.g. first add-on from `jonisb/MFK`)

1. Publish the add-on's release ZIP and `.sha256` sidecar in its own repo first (so asset verification succeeds).
2. Add the entry to `tools/sources.json` **including its `version`**, commit, and push to `master`.
   - `version` is **required when adding an add-on that is not yet in the index.** The generator resolves a version as `--version` override → version already in the existing index → `version` in `sources.json`. A brand-new add-on has no indexed version, so omitting it aborts with `No version for <id>; add version in sources.json or use --addon <id> --version VERSION` — which fails the `prepare` job.
   - After the add-on is in the index, the key can be dropped: subsequent versions are carried forward from the index (updated by its own release's `repository_dispatch`).
3. `prepare.yml` automatically detects the new origin, bumps `repository.jonisb/addon.xml`, commits the bump, pushes the new `v<version>` tag, releases the updated repository add-on, and regenerates all indexes.

### Add-on from an EXISTING origin (or a new version of an already-configured add-on)

- **New version of an existing add-on:** If the plugin repo has the `repository_dispatch` notify step and `REPO_DISPATCH_TOKEN` configured, releasing the plugin automatically refreshes the indexes here — no commit to `Kodi_addons` is needed.
- **Second add-on from an already-configured origin:** Add it to `tools/sources.json` and push to `master` (routing is unchanged, so `prepare.yml` is a no-op), then trigger an `addon-released` dispatch or regenerate indexes locally with `python3 tools/build_repo.py` and push the index files. Do not commit any ZIPs or their sidecars.
