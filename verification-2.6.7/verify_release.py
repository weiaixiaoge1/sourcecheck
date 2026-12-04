from pathlib import Path
import difflib, hashlib, io, json, re, shutil, subprocess, zipfile
ROOT=Path(__file__).resolve().parents[1]
OUT=Path(__file__).resolve().parent
DEST=Path('/sdcard/Download/DSH-Go')
APK=ROOT/'源体检.apk'
PREV=DEST/'源体检-2.6.6.apk'
BT='/usr/lib/android-sdk/build-tools/debian/'
CERT='1308a2d399bc90fa3da9481e546e4c0d76bf65e89e0993d5e2fc233d520244e0'
def run(args,log):
    with (OUT/log).open('w') as f: subprocess.run(args,cwd=ROOT,stdout=f,stderr=subprocess.STDOUT,check=True)
    return (OUT/log).read_text()
def sha(data): return hashlib.sha256(data).hexdigest()
main=(ROOT/'android/src/com/yg/sourcecheck/MainActivity.java').read_text()
assert 'APP_VERSION = "2.6.7"' in main
assert 'addButton(listTools,"清空列表",new View.OnClickListener(){public void onClick(View v){clearImports();}},0)' in main
assert main.index('addButton(listTools,"清空列表"') < main.index('list=new ListView(this)')
clear=main[main.index('    private void clearImports(){'):main.index('    private String readFile(',main.index('    private void clearImports(){'))]
assert clear.count('if(checking||importing)') == 2
for token in ['setNegativeButton("取消",null)', 'setPositiveButton("清空"', 'importing=true;sources.clear();savedResults.clear();', 'search.setText("")', 'filterSpinner.setSelection(0)', 'progress.setVisibility(View.GONE)', 'persistState();', '原始源文件和已导出的报告保留']:
    assert token in clear, token
# Only fixed private directories may be removed; no arbitrary row path or SAF deletion.
assert 'deleteTree(new File(getFilesDir(),"imports"))' in clear
assert 'deleteTree(new File(getFilesDir(),"results"))' in clear
assert clear.count('deleteTree(')==2
assert 'DocumentsContract.deleteDocument' not in clear and '.path' not in clear
py=run(['python3','-m','unittest','discover','-s','tests','-p','test_*.py'],'tests.log')
j=run(['sh','tests/run_java_tests.sh'],'java-tests.log')
assert py.rstrip().endswith('OK')
pyn=int(re.search(r'Ran (\d+) tests',py).group(1));assert pyn>=115
counts={n:int(c) for n,c in re.findall(r'(\w+Test): (\d+) assertions passed',j)}
assert sum(counts.values())>=4263
run(['sh','build_apk.sh'],'build.log')
sig=run([BT+'apksigner','verify','--verbose','--print-certs',str(APK)],'signature.log')
prevsig=run([BT+'apksigner','verify','--verbose','--print-certs',str(PREV)],'previous-signature.log')
for text in [sig,prevsig]: assert re.search(r'Signer #1 certificate SHA-256 digest: ([a-f0-9]+)',text).group(1)==CERT
for n in [2,3]: assert f'Verified using v{n} scheme (APK Signature Scheme v{n}): true' in sig
assert 'Verification successful' in run([BT+'zipalign','-c','-v','4',str(APK)],'alignment.log')
badge=run([BT+'aapt','dump','badging',str(APK)],'badging.log')
assert "versionCode='42' versionName='2.6.7'" in badge
assert "sdkVersion:'26'" in badge and "native-code: 'arm64-v8a'" in badge
source=(ROOT/'android/src/main/assets/python/spider_check.py').read_bytes()
assert b"CHECKER_VERSION = '2.6.7'" in source
with zipfile.ZipFile(APK) as z, zipfile.ZipFile(PREV) as old:
    assert z.testzip() is None
    build=json.loads(z.read('assets/chaquopy/build.json'))
    assert len(build['assets'])==19
    for name,value in build['assets'].items(): assert hashlib.sha1(z.read('assets/chaquopy/'+name)).hexdigest()==value
    with zipfile.ZipFile(io.BytesIO(z.read('assets/chaquopy/app.imy'))) as a: assert a.read('spider_check.py')==source
    libs=[n for n in z.namelist() if n.startswith('lib/arm64-v8a/') and n.endswith('.so')]
    assert len(libs)==9
    for n in libs: assert z.read(n)==old.read(n)
    with zipfile.ZipFile(io.BytesIO(z.read('assets/chaquopy/requirements-arm64-v8a.imy'))) as r:
        assert len([n for n in r.namelist() if n.startswith('Crypto/') and n.endswith('.so')])==40
    dex=z.read('classes.dex')
    for value in ['2.6.7','清空列表','清空全部 ','原始源文件和已导出的报告保留。']:
        assert value.encode() in dex, value
chunks=[]
for prev in (OUT/'before').rglob('*'):
    if not prev.is_file(): continue
    rel=str(prev.relative_to(OUT/'before'))
    chunks.extend(difflib.unified_diff(prev.read_text().splitlines(True),(ROOT/rel).read_text().splitlines(True),fromfile='2.6.6/'+rel,tofile='2.6.7/'+rel))
(OUT/'source-diff.patch').write_text(''.join(chunks))
checksum=sha(APK.read_bytes())
report={'app_version':'2.6.7','version_code':42,'previous_version':'2.6.6','previous_version_code':41,'apk_bytes':APK.stat().st_size,'sha256':checksum,'signing_certificate_sha256':CERT,'same_signing_certificate_as_previous':True,'v2_signature_verified':True,'v3_signature_verified':True,'zip_alignment_verified':True,'runtime_assets_verified':19,'native_libraries_verified':9,'crypto_extensions_verified':40,'regression':{'python_tests':pyn,'java_assertions':counts,'java_assertions_total':sum(counts.values())},'clear_button':{'main_screen_above_list':True,'confirmation_required':True,'confirms_all_including_filtered_sources':True,'busy_guard_before_and_after_confirmation':True,'private_imports_and_results_only':True,'originals_and_exported_reports_preserved':True,'blocks_new_imports_during_cleanup':True,'search_filter_progress_reset':True,'empty_state_persisted':True,'verification':'source wiring checks and Android build','on_device_ui_tested':False}}
(OUT/'verification.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n')
(OUT/'源体检-2.6.7.sha256').write_text(checksum+'  源体检-2.6.7.apk\n')
notes=f'''# 源体检 2.6.7 · 清空列表按钮

版本2.6.7（versionCode 42），与2.6.6同签名，可覆盖安装。Android 8+、arm64-v8a。

列表上方、状态文字右侧新增“清空列表”，设置内原有“清空导入”入口继续保留。

- 点击后显示确认框，列出全部源数量。清空包含被搜索或状态筛选隐藏的源。
- 点“取消”保留列表；点“清空”删除应用内导入副本、检测结果和历史记录。原始源文件、已导出的报告和检测设置保留。
- 检测或导入期间先停止任务；清理过程中暂缓新导入，避免新副本被一起删除。
- 清空后重置搜索、状态筛选和进度，并保存空列表。

Python {pyn}项测试、Java {sum(counts.values())}条断言通过；Android编译、同证书、v2/v3签名、zipalign、19项资产哈希、9个原生库及40个加密扩展检查通过。新增按钮与清空流程经过源码接线检查及构建验证，尚未真机点击复测。

安装后复测：列表上方“清空列表” → 先点取消确认保留，再点清空确认列表归零；重新打开应用确认仍为空，核对原文件仍在，然后重新导入一个.py。

APK：{APK.stat().st_size:,}字节。
SHA-256：{checksum}
'''
(OUT/'说明.md').write_text(notes)
for src,name in [(APK,'源体检-2.6.7.apk'),(OUT/'说明.md','源体检-2.6.7-说明.md'),(OUT/'verification.json','源体检-2.6.7-校验.json'),(OUT/'source-diff.patch','源体检-2.6.7-源码差异.patch'),(OUT/'源体检-2.6.7.sha256','源体检-2.6.7.sha256')]:
    dst=DEST/name
    assert not dst.exists(),str(dst)
    shutil.copy2(src,dst)
    assert sha(src.read_bytes())==sha(dst.read_bytes())
print(json.dumps(report,ensure_ascii=False,indent=2))
