import hashlib
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

import build_support


class BuildSupportTest(unittest.TestCase):
    def test_repository_version_identity_is_consistent(self):
        version, code = build_support.versions()
        self.assertEqual(version, '2.6.7')
        self.assertEqual(code, 42)

    def test_release_tag_must_match_app_version(self):
        with self.assertRaisesRegex(ValueError, 'tag does not match'):
            build_support.versions(ref='refs/tags/v2.6.8')

    def test_release_tag_matches_app_version(self):
        self.assertEqual(build_support.versions(ref='refs/tags/v2.6.7'), ('2.6.7', 42))

    def test_sync_embeds_current_checker_and_updates_only_app_hash(self):
        with tempfile.TemporaryDirectory() as temp:
            assets = Path(temp)
            old_source = b"CHECKER_VERSION = 'stale'\n"
            current = assets / 'app.imy'
            with zipfile.ZipFile(current, 'w') as archive:
                archive.writestr('spider_check.py', old_source)
            runtime = b'cached runtime'
            (assets / 'stdlib.imy').write_bytes(runtime)
            manifest = {
                'python_version': '3.10',
                'assets': {
                    'app.imy': hashlib.sha1(current.read_bytes()).hexdigest(),
                    'stdlib.imy': hashlib.sha1(runtime).hexdigest(),
                },
            }
            (assets / 'build.json').write_text(json.dumps(manifest))
            build_support.sync_assets(assets)
            source = (build_support.ROOT / 'android/src/main/assets/python/spider_check.py').read_bytes()
            with zipfile.ZipFile(current) as archive:
                self.assertEqual(archive.read('spider_check.py'), source)
            updated = json.loads((assets / 'build.json').read_text())
            self.assertEqual(updated['assets']['app.imy'], hashlib.sha1(current.read_bytes()).hexdigest())
            self.assertEqual(updated['assets']['stdlib.imy'], hashlib.sha1(runtime).hexdigest())

    def test_sync_rejects_corrupt_cached_runtime_hash(self):
        with tempfile.TemporaryDirectory() as temp:
            assets = Path(temp)
            with zipfile.ZipFile(assets / 'app.imy', 'w') as archive:
                archive.writestr('spider_check.py', b'pass\n')
            (assets / 'runtime.imy').write_bytes(b'corrupt')
            manifest = {'python_version': '3.10', 'assets': {
                'app.imy': hashlib.sha1((assets / 'app.imy').read_bytes()).hexdigest(),
                'runtime.imy': 'not-the-actual-hash',
            }}
            (assets / 'build.json').write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, 'Cached runtime asset hash mismatch'):
                build_support.sync_assets(assets)


if __name__ == '__main__':
    unittest.main()
