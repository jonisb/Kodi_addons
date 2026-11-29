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

## Release the repository addon

1. Before tagging, run `python3 tools/build_repo.py --prepare-manifest` if routing changes. It updates the `<dir>` blocks and bumps the patch version only if routing actually changed. For other releases after the first, raise the version in `repository.jonisb/addon.xml` manually. Commit and push the prepared source to `master` first.
2. From the current `master` tip, push the tag matching `repository.jonisb/addon.xml`. For the first release (`0.0.1`):

   ```bash
   git tag v0.0.1
   git push origin v0.0.1
   ```

   The workflow triggers on `v*` but accepts only stable numeric tags matching the manifest. Keep `master` at the tagged commit until the run finishes.

The tag push starts one run of [the release workflow](.github/workflows/release.yml). It builds the installer from the tagged manifest, publishes the ZIP and `.sha256` to GitHub Releases, then verifies the published assets and regenerates **all** indexes. Asset verification has up to five attempts to allow for publication delays; if any ZIP or sidecar still fails verification, the job fails without pushing an index. Only the add-on selected on the command line (`--addon repository.jonisb`) takes its version from the tag; every other configured add-on retains its indexed version (or its configured initial version).

On success, `master` gets at most one bot commit containing only `feeds/*.xml`, their `.md5` files, `addons.xml`, and `addons.xml.md5`. The tag still points to the source commit; the ZIP and `.sha256` live in Releases, not Git. The workflow skips a commit when the indexes are unchanged and refuses to push changed indexes if `master` advanced. In that case the release may already exist; regenerate on the current `master` with `python3 tools/build_repo.py --addon repository.jonisb --version <released-version>` and review the diff before committing the indexes. Direct pushes by `GITHUB_TOKEN` must be allowed on `master`.

The committed `addons.xml`/`feeds/` for `0.0.1` were produced locally with the same generator, substituting the local `--build-installer` ZIP and its sidecar for the not-yet-published release assets. They are what CI regenerates from the published release, so the first run's bot commit should be empty and skipped.

**Why prepare before tagging?** The installer needs its final routing before it can be published, and the index generator needs that published installer before it can advertise it. The workflow never runs `--prepare-manifest` or bumps the manifest: it only writes indexes after release. Its branch commit does not trigger this tag-only workflow. `--dry-run` shows routes, but does not validate assets. If you change or remove the repository addon's own update origin, existing installations may need a manual reinstall.

## Installing in Kodi

1. After the release workflow succeeds, download `repository.jonisb-<version>.zip` from [this repo's Releases](https://github.com/jonisb/Kodi_addons/releases).
2. In Kodi, enable **Settings → System → Add-ons → Unknown sources**.
3. Go to **Add-ons → Install from zip file** and select the downloaded ZIP. This is a one-time manual bootstrap; Kodi can get subsequent repository-addon versions from its feed.
4. Go to **Add-ons → Install from repository → jonisb Kodi Add-on Repository** to install add-ons.

## Adding another addon

This repository currently publishes only `repository.jonisb`; `plugin.video.mfk` (from [jonisb/MFK](https://github.com/jonisb/MFK)) will be added later, once this single-add-on flow is verified end to end. Adding any add-on is two things:

1. A `tools/sources.json` entry with its `url_template` (`https://github.com/<owner>/<repo>/releases/download/v{version}/<addon-id>-{version}.zip`) and, optionally, an initial `version`; optional `artdir` applies to the entire origin.
2. That add-on's release publishing `<addon-id>-<version>.zip` **and** its `.sha256` sidecar — the generator verifies both before writing any index and fails loudly otherwise.

Publish the add-on's ZIP and `.sha256` under its `v<version>` tag first. If the add-on introduces or changes an origin, prepare and release the repository addon as described above (a new `<dir>` needs a repository version bump) before publishing the new indexes. Then regenerate and review the diff:

```bash
python3 tools/build_repo.py --addon repository.jonisb --tag v0.0.1  # substitute released tag
```

`--addon`/`--version`/`--tag` only override the selected add-on's version: the run always regenerates **every** configured add-on, carrying the others forward from the existing index. Commit and push all generated indexes to `master`. Do not commit any ZIPs or their sidecars.
