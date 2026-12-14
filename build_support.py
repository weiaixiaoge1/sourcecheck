#!/usr/bin/env python3
"""Keep cached Android builds tied to the current source and release identity."""
import argparse
import ast
import hashlib
import io
import json
import re
import subprocess
import zipfile
from pathlib import Path
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parent
ANDROID = '{http://schemas.android.com/apk/res/android}'
RELEASE_CERT = '1308a2d399bc90fa3da9481e546e4c0d76bf65e89e0993d5e2fc233d520244e0'


def versions(root=ROOT, ref=None):
    manifest = ElementTree.parse(root / 'android/AndroidManifest.xml').getroot()
    version = manifest.attrib[ANDROID + 'versionName']
    code = int(manifest.attrib[ANDROID + 'versionCode'])
    if not re.fullmatch(r'\d+\.\d+\.\d+', version) or code < 1:
        raise ValueError('Expected positive versionCode and a numeric x.y.z version')
    main = (root / 'android/src/com/yg/sourcecheck/MainActivity.java').read_text()
    match = re.search(r'APP_VERSION\s*=\s*"([^"]+)"', main)
    if not match or match.group(1) != version:
        raise ValueError('MainActivity APP_VERSION does not match manifest')
    checker = ast.parse((root / 'android/src/main/assets/python/spider_check.py').read_bytes())
    checker_versions = [n.value.value for n in checker.body
                        if isinstance(n, ast.Assign) and isinstance(n.value, ast.Constant)
                        and any(isinstance(t, ast.Name) and t.id == 'CHECKER_VERSION'
                                for t in n.targets)]
    if checker_versions != [version]:
        raise ValueError('Python CHECKER_VERSION does not match manifest')
    strings = ElementTree.parse(root / 'android/res/values/strings.xml').getroot()
    label = next((n.text for n in strings if n.attrib.get('name') == 'app_version'), None)
    if label != '版本 ' + version:
        raise ValueError('Resource app_version does not match manifest')
    if ref is not None and ref != 'refs/tags/v' + version:
        raise ValueError('Release tag does not match manifest version: ' + ref)
    return version, code


def sync_assets(assets, root=ROOT):
    """Only mutate the build's private assets copy, never the committed cache."""
    manifest_path = assets / 'build.json'
    build = json.loads(manifest_path.read_text())
    expected = build['assets']
    actual = {p.relative_to(assets).as_posix() for p in assets.rglob('*')
              if p.is_file() and p != manifest_path}
    if set(expected) != actual or build['python_version'] != '3.10':
        raise ValueError('Chaquopy asset manifest coverage/version mismatch')
    # app.imy is intentionally replaced below. Other cached runtime inputs must
    # still match their committed manifest, rather than silently rehashing corruption.
    for name, digest in expected.items():
        if name != 'app.imy' and hashlib.sha1((assets / name).read_bytes()).hexdigest() != digest:
            raise ValueError('Cached runtime asset hash mismatch: ' + name)
    source = (root / 'android/src/main/assets/python/spider_check.py').read_bytes()
    ast.parse(source, feature_version=(3, 10))
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w', zipfile.ZIP_DEFLATED) as app:
        entry = zipfile.ZipInfo('spider_check.py', (1980, 1, 1, 0, 0, 0))
        entry.compress_type = zipfile.ZIP_DEFLATED
        entry.external_attr = 0o644 << 16
        app.writestr(entry, source)
    (assets / 'app.imy').write_bytes(data.getvalue())
    expected['app.imy'] = hashlib.sha1(data.getvalue()).hexdigest()
    manifest_path.write_text(json.dumps(build, ensure_ascii=False, separators=(',', ':')))


def verify_apk(apk_path, tools, root=ROOT, release=False):
    version, code = versions(root)
    with zipfile.ZipFile(apk_path) as apk:
        if apk.testzip() is not None:
            raise ValueError('Corrupt APK')
        build = json.loads(apk.read('assets/chaquopy/build.json'))
        for name, digest in build['assets'].items():
            if hashlib.sha1(apk.read('assets/chaquopy/' + name)).hexdigest() != digest:
                raise ValueError('Packaged runtime asset hash mismatch: ' + name)
        with zipfile.ZipFile(io.BytesIO(apk.read('assets/chaquopy/app.imy'))) as app:
            if app.read('spider_check.py') != (root / 'android/src/main/assets/python/spider_check.py').read_bytes():
                raise ValueError('APK contains stale Python checker')
    badging = subprocess.check_output([str(tools / 'aapt'), 'dump', 'badging', str(apk_path)], text=True)
    identity = "name='com.yg.sourcecheck' versionCode='%d' versionName='%s'" % (code, version)
    if identity not in badging:
        raise ValueError('APK package/version identity mismatch')
    signature = subprocess.check_output([str(tools / 'apksigner'), 'verify', '--verbose', '--print-certs', str(apk_path)], text=True)
    for scheme in (2, 3):
        if 'Verified using v%d scheme (APK Signature Scheme v%d): true' % (scheme, scheme) not in signature:
            raise ValueError('APK v%d signature not verified' % scheme)
    if release and 'Signer #1 certificate SHA-256 digest: ' + RELEASE_CERT not in signature:
        raise ValueError('APK is not signed with the original release certificate')
    subprocess.run([str(tools / 'zipalign'), '-c', '4', str(apk_path)], check=True)
    print('Verified APK: version=%s code=%d current_checker=true release_certificate=%s' % (version, code, release))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('version', 'sync', 'verify'))
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--ref')
    parser.add_argument('--assets', type=Path)
    parser.add_argument('--apk', type=Path)
    parser.add_argument('--tools', type=Path)
    parser.add_argument('--release', action='store_true')
    args = parser.parse_args()
    if args.action == 'version':
        print(versions(args.root, args.ref)[0])
    elif args.action == 'sync':
        if args.assets is None:
            parser.error('sync requires --assets')
        sync_assets(args.assets, args.root)
    else:
        if args.apk is None or args.tools is None:
            parser.error('verify requires --apk and --tools')
        verify_apk(args.apk, args.tools, args.root, args.release)


if __name__ == '__main__':
    main()
