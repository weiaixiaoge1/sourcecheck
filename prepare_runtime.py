#!/usr/bin/env python3
"""Build Chaquopy 17.2 / CPython 3.10 assets for the manual Android APK packager."""
from pathlib import Path
import hashlib, json, shutil, zipfile
ROOT=Path(__file__).resolve().parent
ART=ROOT.parent/'python-runtime-research'/'artifacts'
ST=ROOT/'runtime'/'staging'
AS=ST/'assets'/'chaquopy'
LIB=ST/'lib'/'arm64-v8a'
PY=ROOT/'android'/'src'/'main'/'assets'/'python'/'spider_check.py'
VERSION='17.2.0'
WHEELS=ROOT/'runtime'/'wheels'/'android'

def copy(src,dst):
    dst.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(src,dst)

def main():
    if ST.exists():shutil.rmtree(ST)
    AS.mkdir(parents=True);LIB.mkdir(parents=True)
    copy(ART/'chaquopy_java-17.2.0.jar',ST/'chaquopy_java.jar')
    copy(ART/'annotations-java5-15.0.jar',ST/'annotations.jar')
    copy(ART/'bootstrap-17.2.0-3.10.imy',AS/'bootstrap.imy')
    copy(ART/'stdlib.zip',AS/'stdlib-common.imy')
    copy(ART/'libchaquopy_java-17.2.0-3.10-arm64-v8a.so',LIB/'libchaquopy_java.so')
    boot=AS/'bootstrap-native'/'arm64-v8a';(boot/'java').mkdir(parents=True)
    copy(ART/'chaquopy-17.2.0-3.10-arm64-v8a.so',boot/'java'/'chaquopy.so')
    bootstrap_modules=('_bz2','_ctypes','_datetime','_lzma','_random','_sha512','_struct','binascii','math','mmap','zlib')
    with zipfile.ZipFile(ART/'target-arm64.zip') as srczip:
        modules=[]
        for member in srczip.namelist():
            if member.endswith('/'):continue
            if member.startswith('jniLibs/arm64-v8a/'):
                (LIB/Path(member).name).write_bytes(srczip.read(member))
            elif member.startswith('lib-dynload/arm64-v8a/'):
                basename=Path(member).name
                module=basename.split('.cpython-',1)[0]
                if module in bootstrap_modules:
                    (boot/(module+'.so')).write_bytes(srczip.read(member))
                else:
                    modules.append((module+'.so',srczip.read(member)))
    with zipfile.ZipFile(AS/'stdlib-arm64-v8a.imy','w',zipfile.ZIP_STORED) as z:
        for name,data in modules:z.writestr(name,data)
    with zipfile.ZipFile(AS/'app.imy','w',zipfile.ZIP_DEFLATED) as z:z.write(PY,'spider_check.py')
    # Frequently-used Spider dependencies shipped with the app; additional
    # Android/CPython-compatible wheels in this directory are bundled too.
    required_wheels=('requests-2.34.2-py3-none-any.whl','certifi-2026.11.20-py3-none-any.whl','charset_normalizer-3.5.3-py3-none-any.whl','idna-3.20-py3-none-any.whl','urllib3-2.8.0-py3-none-any.whl','pycryptodome-3.21.0-0-cp310-cp310-android_24_arm64_v8a.whl')
    available_wheels={p.name for p in WHEELS.glob('*.whl')}
    missing=set(required_wheels)-available_wheels
    if missing: raise FileNotFoundError('Missing required Android wheels: '+', '.join(sorted(missing)))
    wheel_names=list(required_wheels)+sorted(available_wheels-set(required_wheels))
    reqs=AS/'requirements-common.imy'
    crypto_wheel='pycryptodome-3.21.0-0-cp310-cp310-android_24_arm64_v8a.whl'
    crypto_digest='8c9a9e983fee98565c305ac3f6a6d6e2ca90ccbc302eabd1ec5c521c047e5274'
    native_counts={}
    with zipfile.ZipFile(reqs,'w',zipfile.ZIP_DEFLATED) as z, zipfile.ZipFile(AS/'requirements-arm64-v8a.imy','w',zipfile.ZIP_STORED) as native:
        for wheel_name in wheel_names:
            wheel=WHEELS/wheel_name
            if wheel_name==crypto_wheel and hashlib.sha256(wheel.read_bytes()).hexdigest()!=crypto_digest:
                raise ValueError('PyCryptodome Android wheel hash mismatch')
            with zipfile.ZipFile(wheel) as wz:
                if wz.testzip() is not None: raise ValueError('Corrupt wheel: '+wheel_name)
                for item in wz.namelist():
                    if item.endswith('/') or item.endswith('.dist-info/RECORD') or item.endswith('.dist-info/WHEEL') or item.endswith('.dist-info/INSTALLER') or item.endswith('.dist-info/REQUESTED') or item.endswith('.dist-info/direct_url.json'):
                        continue
                    if item.startswith('/') or '..' in Path(item).parts: raise ValueError('Invalid wheel path: '+item)
                    data=wz.read(item)
                    if item.endswith('.so'):
                        if 'android_' not in wheel_name or 'cp310' not in wheel_name:
                            raise ValueError('Native wheel must target Android CPython 3.10: '+wheel_name)
                        if data[:4]!=b'\x7fELF' or int.from_bytes(data[18:20],'little')!=183:
                            raise ValueError('Native requirement is not Android arm64 ELF: '+item)
                        native.writestr(item,data)
                        native_counts[wheel_name]=native_counts.get(wheel_name,0)+1
                    else:
                        z.writestr(item,data)
    assert native_counts.get(crypto_wheel)==40, 'Expected 40 PyCryptodome Android extensions'
    cacert=ROOT.parent/'python-runtime-research'/'source'/'product'/'gradle-plugin'/'src'/'main'/'resources'/'com'/'chaquo'/'python'/'cacert.pem'
    copy(cacert,AS/'cacert.pem')
    hashes={p.relative_to(AS).as_posix():hashlib.sha1(p.read_bytes()).hexdigest() for p in sorted(AS.rglob('*')) if p.is_file() and p.name!='build.json'}
    (AS/'build.json').write_text(json.dumps({'python_version':'3.10','assets':hashes,'extract_packages':[]},ensure_ascii=False,separators=(',',':')),encoding='utf-8')
    # Enforce exact manifest coverage and the two runtime special directories.
    actual={p.relative_to(AS).as_posix() for p in AS.rglob('*') if p.is_file() and p.name!='build.json'}
    assert actual==set(hashes),(actual-set(hashes),set(hashes)-actual)
    assert all(LIB.glob('*.so')) and len(list(LIB.glob('*.so')))>=9
    print('Prepared Chaquopy',VERSION,'Python 3.10 assets:',len(hashes),'native libraries:',len(list(LIB.glob('*.so'))),'runtime bytes:',sum(p.stat().st_size for p in ST.rglob('*') if p.is_file()))
if __name__=='__main__':main()
