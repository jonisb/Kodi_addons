import hashlib
import io
import importlib.util
import json
import pathlib
import sys
import tempfile
import unittest
from unittest import mock
import xml.etree.ElementTree as ET
import zipfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('build_repo', ROOT / 'tools' / 'build_repo.py')
build_repo = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = build_repo
spec.loader.exec_module(build_repo)

class ReleaseRoutingTests(unittest.TestCase):
    def test_release_path_is_inside_metadata(self):
        block = '<addon id="plugin.test" version="1.2"><extension point="xbmc.addon.metadata"><summary>Test</summary></extension></addon>'
        result = build_repo.add_release_path(block, 'v1.2/plugin.test-1.2.zip')
        root = ET.fromstring(result)
        self.assertEqual(root.find("extension[@point='xbmc.addon.metadata']/path").text, 'v1.2/plugin.test-1.2.zip')

    def test_distinct_release_origins_use_separate_feeds(self):
        a = build_repo.release_location('https://github.com/a/one/releases/download/v1/plugin.a-1.zip', 'plugin.a', '1')
        b = build_repo.release_location('https://github.com/b/two/releases/download/v2/plugin.b-2.zip', 'plugin.b', '2')
        self.assertEqual(a, ('https://github.com/a/one/releases/download/', 'v1/plugin.a-1.zip'))
        self.assertEqual(b, ('https://github.com/b/two/releases/download/', 'v2/plugin.b-2.zip'))
        paths = build_repo.feed_paths([a[0], b[0]], a[0])
        self.assertEqual(paths[a[0]], 'addons.xml')
        self.assertEqual(paths[b[0]], 'feeds/b-two.xml')
        self.assertNotEqual(paths[a[0]], paths[b[0]])

    def test_readable_origin_feed_names_sanitization_and_collision_guards(self):
        mfk = 'https://github.com/jonisb/MFK/releases/download/'
        repo = 'https://github.com/jonisb/Kodi_addons/releases/download/'
        other_mfk = 'https://github.com/other/MFK/releases/download/'
        paths = build_repo.feed_paths([mfk, repo, other_mfk], mfk, aggregate=True)
        self.assertEqual(paths, {
            mfk: 'feeds/jonisb-MFK.xml',
            repo: 'feeds/jonisb-Kodi_addons.xml',
            other_mfk: 'feeds/other-MFK.xml',
        })
        # Stable across repeated calls and input orders
        self.assertEqual(build_repo.feed_paths([other_mfk, repo, mfk], mfk, aggregate=True), paths)
        # Unsafe characters and consecutive/edge dots are sanitized deterministically
        weird = 'https://github.com/my%20org/.weird..repo./releases/download/'
        self.assertEqual(build_repo.origin_feed_path(weird), 'feeds/my_20org-weird_repo.xml')
        # Invalid origin rejected
        with self.assertRaisesRegex(ValueError, 'Unsupported'):
            build_repo.origin_feed_path('https://example.com/a/b/releases/download/')
        # Case-insensitive collision rejected (cross-platform safety on Windows/macOS)
        with self.assertRaisesRegex(ValueError, 'collision'):
            build_repo.feed_paths([
                'https://github.com/jonisb/MFK/releases/download/',
                'https://github.com/jonisb/mfk/releases/download/',
            ], 'https://github.com/jonisb/MFK/releases/download/', aggregate=True)

    def test_previous_versions_reads_readable_feed_filenames(self):
        scratch = pathlib.Path.home() / 'AppData/Local/hermes/cache/scratch'
        with tempfile.TemporaryDirectory(dir=scratch if scratch.is_dir() else None) as folder:
            root = pathlib.Path(folder)
            manifest = root / 'repository.jonisb/addon.xml'
            manifest.parent.mkdir()
            manifest.write_text(
                '<addon id="repository.jonisb" version="1.0.4">'
                '<extension point="xbmc.addon.repository">'
                f'<dir><info>{build_repo.RAW_BASE}feeds/jonisb-MFK.xml</info></dir>'
                '</extension></addon>',
                encoding='utf-8',
            )
            feed = root / 'feeds/jonisb-MFK.xml'
            feed.parent.mkdir(parents=True, exist_ok=True)
            feed.write_text('<addons><addon id="plugin.video.mfk" version="0.0.3" /></addons>', encoding='utf-8')
            with mock.patch.object(build_repo, 'REPO_ROOT', root):
                self.assertEqual(build_repo.previous_versions()['plugin.video.mfk'], '0.0.3')

    def test_checksum_accepts_kodi_format_and_rejects_mismatch(self):
        data = b'zip bytes'
        digest = hashlib.sha256(data).hexdigest()
        for text in [digest, digest + '\n', digest + '  example.zip\n']:
            with self.subTest(text=text):
                build_repo.verify_sidecar(data, text.encode(), 'url')
        for text in ['0' * 64, digest + '\r\n', digest + '\texample.zip', ' ' + digest]:
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, 'SHA-256'):
                build_repo.verify_sidecar(data, text.encode(), 'url')

    def test_kodi_sidecar_file_format(self):
        scratch = pathlib.Path.home() / 'AppData/Local/hermes/cache/scratch'
        with tempfile.TemporaryDirectory(dir=scratch if scratch.is_dir() else None) as folder:
            archive_path = pathlib.Path(folder) / 'sample.zip'
            with zipfile.ZipFile(archive_path, 'w') as archive:
                archive.writestr('sample/addon.xml', '<addon />')
            data = archive_path.read_bytes()
            expected = hashlib.sha256(data).hexdigest()
            sidecar = pathlib.Path(str(archive_path) + '.sha256')
            sidecar.write_bytes((expected + '  sample.zip\n').encode('ascii'))
            token = sidecar.read_text().split(' ', 1)[0].split('\n', 1)[0]
            build_repo.verify_sidecar(data, sidecar.read_bytes(), str(sidecar))
            self.assertEqual(token, expected)
            print(f'scratch sidecar digest={token}; sha256(zip)={expected}; match={token == expected}')

    def test_missing_sidecar_does_not_write_indexes(self):
        scratch = pathlib.Path.home() / 'AppData/Local/hermes/cache/scratch'
        with tempfile.TemporaryDirectory(dir=scratch if scratch.is_dir() else None) as folder:
            root = pathlib.Path(folder)
            (root / 'repository.jonisb').mkdir()
            (root / 'repository.jonisb/addon.xml').write_bytes((ROOT / 'repository.jonisb/addon.xml').read_bytes())
            (root / 'addons.xml').write_text('<addons />', encoding='utf-8')
            config = {'default_addon': 'plugin.test', 'addons': {'plugin.test': {'version': '1', 'url_template': 'https://github.com/a/b/releases/download/v{version}/plugin.test-{version}.zip'}}}
            sources = root / 'sources.json'
            sources.write_text(json.dumps(config), encoding='utf-8')
            with mock.patch.object(build_repo, 'REPO_ROOT', root), mock.patch.object(build_repo, 'fetch', side_effect=[b'zip', RuntimeError('sidecar missing')]):
                self.assertEqual(build_repo.main(['--sources', str(sources)]), 1)
            self.assertEqual((root / 'addons.xml').read_text(), '<addons />')
            self.assertFalse((root / 'addons.xml.md5').exists())

    def test_aggregate_versions_override_stale_per_origin_feeds(self):
        scratch = pathlib.Path.home() / 'AppData/Local/hermes/cache/scratch'
        with tempfile.TemporaryDirectory(dir=scratch if scratch.is_dir() else None) as folder:
            root = pathlib.Path(folder)
            manifest = root / 'repository.jonisb/addon.xml'
            manifest.parent.mkdir()
            manifest.write_bytes((ROOT / 'repository.jonisb/addon.xml').read_bytes())
            node = ET.parse(manifest).find("extension[@point='xbmc.addon.repository']/dir")
            feed = root / node.findtext('info').removeprefix(build_repo.RAW_BASE)
            feed.parent.mkdir(parents=True, exist_ok=True)
            feed.write_text('<addons><addon id="plugin.video.mfk" version="0.0.2" /></addons>')
            (root / 'addons.xml').write_text('<addons><addon id="plugin.video.mfk" version="0.0.3" /></addons>')
            with mock.patch.object(build_repo, 'REPO_ROOT', root):
                self.assertEqual(build_repo.previous_versions()['plugin.video.mfk'], '0.0.3')

    def test_repository_release_has_its_own_verified_feed(self):
        scratch = pathlib.Path.home() / 'AppData/Local/hermes/cache/scratch'
        with tempfile.TemporaryDirectory(dir=scratch if scratch.is_dir() else None) as folder:
            root = pathlib.Path(folder)
            manifest = root / 'repository.jonisb/addon.xml'
            manifest.parent.mkdir()
            manifest.write_bytes((ROOT / 'repository.jonisb/addon.xml').read_bytes())
            sources = root / 'sources.json'
            # Fixture config, deliberately independent of tools/sources.json: this
            # test covers multi-origin routing (one <dir> per origin) and must not
            # change when the published repository adds or drops an add-on.
            config = {
                'default_addon': 'plugin.video.mfk',
                'addons': {
                    'plugin.video.mfk': {
                        'version': '0.0.3',
                        'url_template': 'https://github.com/jonisb/MFK/releases/download/v{version}/plugin.video.mfk-{version}.zip',
                    },
                    'repository.jonisb': {
                        'url_template': 'https://github.com/jonisb/Kodi_addons/releases/download/v{version}/repository.jonisb-{version}.zip',
                    },
                },
            }
            sources.write_text(json.dumps(config), encoding='utf-8')
            args = ['--sources', str(sources)]
            with mock.patch.object(build_repo, 'REPO_ROOT', root), mock.patch.object(build_repo, 'fetch') as fetch:
                self.assertEqual(build_repo.main([*args, '--prepare-manifest']), 0)
                fetch.assert_not_called()
                repo_bytes = manifest.read_bytes()
                version = ET.fromstring(repo_bytes).get('version')
                self.assertEqual(build_repo.main(['--build-installer', '--tag', 'v' + version]), 0)
                fetch.assert_not_called()
                archive = root / f'repository.jonisb-{version}.zip'
                repo_url = config['addons']['repository.jonisb']['url_template'].format(version=version)
                plugin_url = config['addons']['plugin.video.mfk']['url_template'].format(version='0.0.3')
                buffer = io.BytesIO()
                with zipfile.ZipFile(buffer, 'w') as zf:
                    zf.writestr('plugin.video.mfk/addon.xml', '<addon id="plugin.video.mfk" version="0.0.3"><extension point="xbmc.addon.metadata" /></addon>')
                assets = {repo_url: archive.read_bytes(), plugin_url: buffer.getvalue()}
                for url, data in list(assets.items()):
                    assets[url + '.sha256'] = hashlib.sha256(data).hexdigest().encode()
                self.assertEqual(archive.with_suffix('.zip.sha256').read_bytes().splitlines()[0], assets[repo_url + '.sha256'])
                fetch.side_effect = lambda url, **_: assets[url]
                digest = assets[repo_url + '.sha256']
                assets[repo_url + '.sha256'] = b'0' * 64
                self.assertEqual(build_repo.main(args), 1)
                self.assertFalse((root / 'addons.xml').exists())
                assets[repo_url + '.sha256'] = digest
                self.assertEqual(build_repo.main(args), 0)
                aggregate_bytes = (root / 'addons.xml').read_bytes()
                self.assertEqual((root / 'addons.xml.md5').read_text(), hashlib.md5(aggregate_bytes).hexdigest())
                aggregate = ET.fromstring(aggregate_bytes)
                self.assertEqual({addon.get('id') for addon in aggregate.findall('addon')}, {'plugin.video.mfk', 'repository.jonisb'})
                for addon in aggregate.findall('addon'):
                    self.assertIsNotNone(addon.find("extension[@point='xbmc.addon.metadata']/path"))
                dirs = ET.fromstring(repo_bytes).findall("extension[@point='xbmc.addon.repository']/dir")
                self.assertEqual(len(dirs), 2)
                outputs = {root / 'addons.xml': aggregate_bytes,
                           root / 'addons.xml.md5': (root / 'addons.xml.md5').read_bytes()}
                resolved = {}
                for node in dirs:
                    self.assertEqual(node.findtext('hashes'), 'sha256')
                    feed = root / node.findtext('info').removeprefix(build_repo.RAW_BASE)
                    checksum = feed.with_suffix('.xml.md5')
                    for path in (feed, checksum):
                        outputs[path] = path.read_bytes()
                    self.assertEqual(outputs[checksum].decode(), hashlib.md5(outputs[feed]).hexdigest())
                    addons = ET.fromstring(outputs[feed]).findall('addon')
                    self.assertEqual(len(addons), 1)
                    addon = addons[0]
                    entry = addon.findtext("extension[@point='xbmc.addon.metadata']/path")
                    resolved[addon.get('id')] = node.findtext('datadir') + entry
                self.assertEqual(resolved, {'plugin.video.mfk': plugin_url, 'repository.jonisb': repo_url})
                self.assertEqual(build_repo.main(args), 0)
                self.assertEqual(manifest.read_bytes(), repo_bytes)
                self.assertEqual({path: path.read_bytes() for path in outputs}, outputs)

    def test_full_build_keeps_origins_separate_and_is_idempotent(self):
        scratch = pathlib.Path.home() / 'AppData/Local/hermes/cache/scratch'
        with tempfile.TemporaryDirectory(dir=scratch if scratch.is_dir() else None) as folder:
            root = pathlib.Path(folder)
            (root / 'repository.jonisb').mkdir()
            manifest = root / 'repository.jonisb/addon.xml'
            manifest.write_bytes((ROOT / 'repository.jonisb/addon.xml').read_bytes())
            sources = root / 'sources.json'
            config = {'default_addon': 'plugin.video.mfk', 'addons': {}}
            assets = {}
            for addon, repo in [('plugin.video.mfk', 'jonisb/MFK'), ('plugin.test', 'example/two')]:
                template = f'https://github.com/{repo}/releases/download/v{{version}}/{addon}-{{version}}.zip'
                config['addons'][addon] = {'url_template': template, 'version': '1.2'}
                url = template.format(version='1.2')
                data = io.BytesIO()
                with zipfile.ZipFile(data, 'w') as zf:
                    zf.writestr(f'{addon}/addon.xml', f'<addon id="{addon}" version="1.2"><extension point="xbmc.addon.metadata" /></addon>')
                assets[url] = data.getvalue()
                assets[url + '.sha256'] = (hashlib.sha256(assets[url]).hexdigest() + '  ' + url.rsplit('/', 1)[1] + '\n').encode()
            config['addons']['plugin.test']['artdir'] = 'https://example.test/art/'
            sources.write_text(json.dumps(config), encoding='utf-8')
            with mock.patch.object(build_repo, 'REPO_ROOT', root), mock.patch.object(build_repo, 'fetch', side_effect=lambda url, **kwargs: assets[url]):
                self.assertEqual(build_repo.main(['--sources', str(sources)]), 0)
                dirs = ET.parse(manifest).findall("extension[@point='xbmc.addon.repository']/dir")
                self.assertEqual(len(dirs), 2)
                hashes = {}
                for node in dirs:
                    filename = node.findtext('info').removeprefix(build_repo.RAW_BASE)
                    data = (root / filename).read_bytes()
                    checksum = (root / (filename + '.md5')).read_text()
                    self.assertEqual(checksum, hashlib.md5(data).hexdigest())
                    hashes[filename] = checksum
                    addons = ET.fromstring(data).findall('addon')
                    self.assertEqual(len(addons), 1)
                    path = addons[0].findtext("extension[@point='xbmc.addon.metadata']/path")
                    resolved = node.findtext('datadir') + path
                    self.assertIn(resolved + '.sha256', assets)
                    self.assertEqual(node.findtext('hashes'), 'sha256')
                    if addons[0].get('id') == 'plugin.test':
                        self.assertEqual(node.findtext('artdir'), 'https://example.test/art/')
                    print(f'{filename} -> {resolved} ({checksum})')
                before = manifest.read_bytes()
                self.assertEqual(build_repo.main(['--sources', str(sources)]), 0)
                self.assertEqual(before, manifest.read_bytes())
                self.assertEqual(hashes, {f: (root / (f + '.md5')).read_text() for f in hashes})

if __name__ == '__main__':
    unittest.main()
