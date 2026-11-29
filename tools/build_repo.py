#!/usr/bin/env python3
"""Generate Kodi feeds from verified GitHub Release assets (stdlib only)."""
from __future__ import annotations
import argparse
import hashlib
import io
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SOURCES_PATH = REPO_ROOT / 'tools' / 'sources.json'
RAW_BASE = 'https://raw.githubusercontent.com/jonisb/Kodi_addons/master/'


def normalize_version(version: str | None, tag: str | None) -> str | None:
    if version is not None and tag is not None:
        raise ValueError('Specify either --version or --tag')
    value = (tag[1:] if tag.startswith('v') else tag) if tag is not None else version
    if value is None:
        return None
    value = value.strip()
    if not value or value == '0.0.0' or '..' in value or not re.fullmatch(r'[A-Za-z0-9.+_@~]+', value):
        raise ValueError(f'Invalid Kodi version: {value!r}')
    return value


def release_location(url: str, addon_id: str, version: str) -> tuple[str, str]:
    if not re.fullmatch(r'[A-Za-z0-9_.]+', addon_id) or normalize_version(version, None) != version:
        raise ValueError('Invalid addon ID or version')
    p = urllib.parse.urlsplit(url)
    parts = p.path.split('/')
    if (p.scheme != 'https' or p.netloc.lower() != 'github.com' or p.query or p.fragment or
        len(parts) != 7 or parts[3:5] != ['releases', 'download'] or
        not all(parts[i] and parts[i] not in ('.', '..') for i in (1, 2, 5)) or
        parts[6] != f'{addon_id}-{version}.zip' or '%' in parts[5] or '\\' in url):
        raise ValueError(f'Expected GitHub Release URL with canonical ZIP name: {url}')
    return f'https://github.com/{parts[1]}/{parts[2]}/releases/download/', f'{parts[5]}/{parts[6]}'


_WINDOWS_RESERVED_STEMS = re.compile(r'^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])$', re.IGNORECASE)


def _sanitize_slug_part(part: str) -> str:
    """Sanitize one GitHub owner or repo segment for cross-platform filenames and URL paths."""
    cleaned = re.sub(r'[^A-Za-z0-9._-]+', '_', part)
    cleaned = re.sub(r'\.{2,}', '_', cleaned).strip('.')
    if not cleaned:
        raise ValueError(f'Origin segment {part!r} cannot be mapped to a safe filename')
    if _WINDOWS_RESERVED_STEMS.fullmatch(cleaned.split('.', 1)[0]):
        raise ValueError(f'Origin segment {part!r} is a Windows reserved filename stem')
    return cleaned


def origin_feed_path(origin: str) -> str:
    """Map a GitHub Releases origin URL to a stable, readable feed path: feeds/<owner>-<repo>.xml.

    Including the GitHub owner avoids collisions if two different owners host repositories
    with the same name, while remaining deterministic across runs.
    """
    p = urllib.parse.urlsplit(origin)
    parts = p.path.split('/')
    if (p.scheme != 'https' or p.netloc.lower() != 'github.com' or p.query or p.fragment or
        len(parts) != 6 or parts[3:6] != ['releases', 'download', ''] or
        not all(parts[i] and parts[i] not in ('.', '..') for i in (1, 2))):
        raise ValueError(f'Unsupported GitHub Releases origin: {origin}')
    owner = _sanitize_slug_part(parts[1])
    repo = _sanitize_slug_part(parts[2])
    stem = f'{owner}-{repo}'
    if _WINDOWS_RESERVED_STEMS.fullmatch(stem.split('.', 1)[0]):
        raise ValueError(f'Unsafe feed filename derived from {origin}: {stem}')
    return f'feeds/{stem}.xml'


def feed_paths(origins: list[str], default_origin: str, *, aggregate: bool = False) -> dict[str, str]:
    if default_origin not in origins:
        raise ValueError('Default origin is missing')
    result = {} if aggregate else {default_origin: 'addons.xml'}
    seen_lower = {path.lower(): origin for origin, path in result.items()}
    for origin in sorted(set(origins) - result.keys()):
        feed = origin_feed_path(origin)
        if feed.lower() in seen_lower:
            raise ValueError(f'Feed filename collision between {seen_lower[feed.lower()]} and {origin}: {feed}')
        seen_lower[feed.lower()] = origin
        result[origin] = feed
    return result


def verify_sidecar(data: bytes, sidecar: bytes, url: str) -> None:
    try:
        digest = re.split(r'[ \n]', sidecar.decode('ascii'), maxsplit=1)[0]
    except UnicodeDecodeError as exc:
        raise ValueError(f'Invalid SHA-256 sidecar at {url}') from exc
    if not re.fullmatch(r'[0-9a-f]{64}', digest):
        raise ValueError(f'Invalid SHA-256 digest in {url}')
    actual = hashlib.sha256(data).hexdigest()
    if actual != digest:
        raise ValueError(f'SHA-256 mismatch for {url}: expected {digest}, computed {actual}')


def fetch(url: str, sidecar: bool = False) -> bytes:
    req = urllib.request.Request(url, headers={'User-Agent': 'jonisb-kodi-repo-builder/2.0'})
    try:
        with urllib.request.urlopen(req, timeout=90) as response:
            if response.status != 200:
                raise RuntimeError(f'HTTP {response.status} for {url}')
            return response.read()
    except urllib.error.HTTPError as exc:
        if sidecar:
            raise RuntimeError(f'SHA-256 sidecar download failed (HTTP {exc.code}) for {url}; upload <zip-name>.sha256 as a release asset before generating the feed') from exc
        raise RuntimeError(f'Download failed (HTTP {exc.code}) for {url}') from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f'Download failed for {url}: {exc.reason}') from exc


def inspect_zip(data: bytes, addon_id: str, version: str) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = [name for name in archive.namelist() if name]
            if not names or {name.split('/')[0] for name in names} != {addon_id}:
                raise ValueError(f'ZIP must contain only the {addon_id}/ top-level folder')
            manifest = archive.read(f'{addon_id}/addon.xml')
    except (zipfile.BadZipFile, KeyError) as exc:
        raise ValueError(f'Invalid ZIP or missing {addon_id}/addon.xml') from exc
    root = ET.fromstring(manifest)
    if root.tag != 'addon' or root.get('id') != addon_id or root.get('version') != version:
        raise ValueError(f'ZIP manifest ID/version does not match {addon_id} {version}')
    return ET.tostring(root, encoding='unicode')


def add_release_path(block: str, path: str) -> str:
    root = ET.fromstring(block)
    extensions = root.findall("extension[@point='xbmc.addon.metadata']")
    if len(extensions) != 1:
        raise ValueError('Expected exactly one xbmc.addon.metadata extension')
    metadata = extensions[0]
    for previous in metadata.findall('path'):
        metadata.remove(previous)
    ET.SubElement(metadata, 'path').text = path
    ET.indent(root, space='  ')
    return ET.tostring(root, encoding='unicode', short_empty_elements=True)


def build_feed(blocks: list[tuple[str, str]]) -> tuple[bytes, str]:
    text = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<addons>\n'
    text += ''.join(block + '\n' for _, block in sorted(blocks)) + '</addons>\n'
    data = text.encode('utf-8')
    ET.fromstring(data)
    return data, hashlib.md5(data).hexdigest()


def previous_versions() -> dict[str, str]:
    result = {}
    # Read only currently advertised feeds, not stale indexes on disk.
    manifest = ET.parse(REPO_ROOT / 'repository.jonisb' / 'addon.xml')
    paths = {'addons.xml'}
    for info in manifest.findall("extension[@point='xbmc.addon.repository']/dir/info"):
        url = info.text or ''
        relative = url.removeprefix(RAW_BASE)
        if (url.startswith(RAW_BASE) and
            re.fullmatch(r'feeds/[A-Za-z0-9_-][A-Za-z0-9._-]*\.xml', relative) and
            '..' not in relative):
            paths.add(relative)
    # The aggregate wins over any stale per-origin files after routing changes.
    for relative in sorted(paths, key=lambda path: (path == 'addons.xml', path)):
        path = REPO_ROOT / relative
        if path.is_file():
            for addon in ET.parse(path).getroot().findall('addon'):
                if addon.get('id') and addon.get('version'):
                    result[addon.get('id')] = addon.get('version')
    return result


def repository_manifest(paths: dict[str, str], artdirs: dict[str, str]) -> tuple[bytes, str, bool]:
    path = REPO_ROOT / 'repository.jonisb' / 'addon.xml'
    data = path.read_bytes()
    root = ET.fromstring(data)
    extension = root.find("extension[@point='xbmc.addon.repository']")
    if extension is None:
        raise ValueError('Repository extension missing')
    desired = []
    for origin, feed in sorted(paths.items(), key=lambda pair: pair[1]):
        node = ET.Element('dir')
        ET.SubElement(node, 'info', {'compressed': 'false'}).text = RAW_BASE + feed
        ET.SubElement(node, 'checksum').text = RAW_BASE + feed + '.md5'
        ET.SubElement(node, 'datadir', {'zip': 'true'}).text = origin
        ET.SubElement(node, 'hashes').text = 'sha256'
        if origin in artdirs:
            ET.SubElement(node, 'artdir').text = artdirs[origin]
        desired.append(node)

    def signature(node):
        return tuple(sorted(node.attrib.items())), [
            (c.tag, tuple(sorted(c.attrib.items())), (c.text or '').strip()) for c in node
        ]
    changed = [signature(x) for x in extension.findall('dir')] != [signature(x) for x in desired]
    if not changed:
        return data, root.get('version'), False
    for node in extension.findall('dir'):
        extension.remove(node)
    extension.extend(desired)
    match = re.fullmatch(r'(\d+)\.(\d+)\.(\d+)', root.get('version', ''))
    if not match:
        raise ValueError('Repository version must be numeric x.y.z for automatic bump')
    version = f'{match[1]}.{match[2]}.{int(match[3]) + 1}'
    root.set('version', version)
    ET.indent(root, space='  ')
    return b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n' + ET.tostring(root, encoding='utf-8') + b'\n', version, True


def package_installer(manifest: bytes, version: str) -> None:
    # Also used by the release workflow; never fetches or rewrites the manifest.
    output = REPO_ROOT / f'repository.jonisb-{version}.zip'
    with zipfile.ZipFile(output, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        info = zipfile.ZipInfo('repository.jonisb/addon.xml', (2020, 1, 1, 0, 0, 0))
        info.compress_type = zipfile.ZIP_DEFLATED
        info.external_attr = 0o644 << 16
        archive.writestr(info, manifest)
    sidecar = Path(str(output) + '.sha256')
    sidecar.write_bytes((hashlib.sha256(output.read_bytes()).hexdigest() + '\n').encode('ascii'))
    print(f'Repository installer: {output.name}')
    print(f'SHA-256 sidecar: {sidecar.name}')


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--addon', help='Configured addon to update (default: default_addon)')
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--version')
    group.add_argument('--tag', help='Version tag, stripping one leading v')
    parser.add_argument('--sources', type=Path, default=DEFAULT_SOURCES_PATH)
    parser.add_argument('--dry-run', action='store_true', help='Show routing only; do not fetch or write')
    parser.add_argument('--build-installer', action='store_true', help='Only build the local installer and SHA-256 sidecar; no network')
    parser.add_argument('--prepare-manifest', action='store_true', help='Update and bump repository routing before releasing; do not generate feeds')
    args = parser.parse_args(argv)
    try:
        requested = normalize_version(args.version, args.tag)
        if args.build_installer:
            if args.prepare_manifest or args.dry_run or args.addon or args.sources != DEFAULT_SOURCES_PATH:
                raise ValueError('--build-installer is a standalone build; only --tag or --version may accompany it')
            manifest = (REPO_ROOT / 'repository.jonisb' / 'addon.xml').read_bytes()
            root = ET.fromstring(manifest)
            version = root.get('version')
            if root.tag != 'addon' or root.get('id') != 'repository.jonisb' or not version:
                raise ValueError('Invalid repository.jonisb manifest ID or version')
            normalize_version(version, None)
            if args.tag is not None and (not re.fullmatch(r'v[0-9]+(?:\.[0-9]+)*', args.tag) or requested != version):
                raise ValueError(f'Tag must be v<numeric version> and match addon.xml version {version}')
            if requested is not None and requested != version:
                raise ValueError(f'Requested version does not match addon.xml version {version}')
            package_installer(manifest, version)
            return 0
        config = json.loads(args.sources.read_text(encoding='utf-8'))
        sources = config['addons']
        selected = args.addon or config['default_addon']
        if selected not in sources or config['default_addon'] not in sources:
            raise ValueError('Selected or default addon is not configured')
        old = previous_versions()
        publishes_self = 'repository.jonisb' in sources
        if publishes_self:
            # Seed the first self entry from the manifest; keep an already
            # advertised version until the publisher explicitly selects a new one.
            local_version = ET.parse(REPO_ROOT / 'repository.jonisb' / 'addon.xml').getroot().get('version')
            if local_version and 'repository.jonisb' not in old and 'version' not in sources['repository.jonisb']:
                old['repository.jonisb'] = local_version
        records = []
        artdirs: dict[str, str] = {}
        for addon_id, spec in sorted(sources.items()):
            version = requested if addon_id == selected and requested else old.get(addon_id) or spec.get('version')
            if not version:
                raise ValueError(f'No version for {addon_id}; add version in sources.json or use --addon {addon_id} --version VERSION')
            normalize_version(version, None)
            url = spec['url_template'].format(addon_id=addon_id, version=version)
            origin, relative = release_location(url, addon_id, version)
            if artdir := spec.get('artdir'):
                arturl = urllib.parse.urlsplit(artdir)
                if arturl.scheme != 'https' or not arturl.netloc or not artdir.endswith('/') or arturl.query or arturl.fragment:
                    raise ValueError(f'artdir for {addon_id} must be an HTTPS directory URL ending in /')
                if artdirs.setdefault(origin, artdir) != artdir:
                    raise ValueError(f'Conflicting artdir values for {origin}')
            records.append((addon_id, version, url, origin, relative))
        default_origin = next(r[3] for r in records if r[0] == config['default_addon'])
        # The aggregate addons.xml is not a Kodi <dir> feed: each Kodi dir
        # must see only entries belonging to its own datadir.
        paths = feed_paths([r[3] for r in records], default_origin, aggregate=publishes_self)
        manifest, repo_version, changed = repository_manifest(paths, artdirs)
        if args.prepare_manifest:
            if args.dry_run or requested is not None or args.addon:
                raise ValueError('--prepare-manifest cannot be combined with --dry-run, --addon, --version or --tag')
            if changed:
                (REPO_ROOT / 'repository.jonisb' / 'addon.xml').write_bytes(manifest)
                print(f'Prepared repository routing; bumped repository.jonisb to {repo_version}; release it before regenerating feeds')
            else:
                print(f'Repository routing already prepared at {repo_version}')
            return 0
        if changed and publishes_self and not args.dry_run:
            raise ValueError('Repository routing changed; run --prepare-manifest, release the new repository version, then regenerate feeds')
        if args.dry_run:
            for addon_id, version, url, origin, relative in records:
                print(f'{addon_id} {version}: feed={paths[origin]} datadir={origin} path={relative} sidecar={url}.sha256')
            manifest_bytes, _, _ = repository_manifest(paths, artdirs)
            for node in ET.fromstring(manifest_bytes).findall("extension[@point='xbmc.addon.repository']/dir"):
                print('dir:', ET.tostring(node, encoding='unicode'))
            return 0
        feeds = {origin: [] for origin in paths}
        for addon_id, version, url, origin, relative in records:
            data = fetch(url)
            print(f'Downloaded {url} ({len(data)} bytes; memory only)', flush=True)
            sidecar = fetch(url + '.sha256', sidecar=True)
            verify_sidecar(data, sidecar, url + '.sha256')
            feeds[origin].append((addon_id, add_release_path(inspect_zip(data, addon_id, version), relative)))
            print(f'Validated {addon_id} {version} and {url}.sha256')
        # Do not write any index until every configured asset has validated.
        # One <dir> per origin; the separate aggregate is never used as a dir.
        outputs = {paths[origin]: build_feed(blocks) for origin, blocks in feeds.items()}
        if publishes_self:
            outputs['addons.xml'] = build_feed([entry for blocks in feeds.values() for entry in blocks])
        for feed, (content, digest) in sorted(outputs.items()):
            dest = REPO_ROOT / feed
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(content)
            Path(str(dest) + '.md5').write_bytes(digest.encode('ascii'))
            print(f'Generated {feed}: {digest}')
        if changed:
            (REPO_ROOT / 'repository.jonisb' / 'addon.xml').write_bytes(manifest)
            print(f'Repository directories changed; bumped repository.jonisb to {repo_version}')
        return 0
    except (ValueError, KeyError, OSError, RuntimeError, ET.ParseError) as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
