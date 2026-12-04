"""Offline regression suite: fixtures only, no third-party network traffic."""
import importlib.util
import json
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

KERNEL = Path(__file__).parents[1] / 'android/src/main/assets/python/spider_check.py'
spec = importlib.util.spec_from_file_location('spider_check', KERNEL)
checker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checker)

GOOD = '''
import json
class Spider:
 def init(self, extend=""):
  self.calls=[]; self.extend=extend
 def getName(self): return "fixture"
 def homeContent(self, filter=False):
  return {"class":[{"type_id":"cat-real","type_name":"Fixture"}],"list":[{"vod_id":"home-real","vod_name":"Home"}]}
 def categoryContent(self, tid, pg, filter, extend):
  assert tid=="cat-real" and pg=="1" and extend=={}
  return {"list":[{"vod_id":"category-real","vod_name":"Category"}],"page":1,"pagecount":1,"total":1}
 def searchContent(self, key, quick, pg="1"):
  assert key and quick is False
  return json.dumps({"list":[{"vod_id":"search-real","vod_name":"Search"}]})
 def detailContent(self, ids):
  assert ids in (["home-real"],["category-real"],["search-real"],["video-real"])
  return {"list":[{"vod_id":ids[0],"vod_name":"Detail","vod_play_from":"line-a$$$line-b","vod_play_url":"Episode 1$opaque$token#Episode 2$second$$$Backup$third"}]}
 def playerContent(self, flag, id, vipFlags):
  assert flag=="line-a" and id=="opaque$token" and vipFlags==[]
  return {"parse":0,"jx":0,"url":"https://media.invalid/fixture.m3u8","header":{}}
'''


# A complete ftyp box: generic binary fixtures need recognizable container bytes.
MP4_HEADER = bytes.fromhex('000000186674797069736f6d0000020069736f6d69736f32')


def scenario_source(*, home=(), categories=(), category_rows=None, home_video=(),
                    search=(), details=None, players=None):
    """A deterministic Spider whose lookups reject invented category/video/play IDs."""
    data = {'home': list(home), 'categories': list(categories),
            'category_rows': category_rows or {}, 'home_video': list(home_video),
            'search': list(search), 'details': details or {}, 'players': players or {}}
    return 'DATA = ' + repr(data) + '\n' + '''
class Spider:
 def init(self, extend=""): pass
 def getName(self): return "bounded local scenario"
 def homeContent(self, filter=False):
  record("home")
  return {"class":DATA["categories"], "list":DATA["home"]}
 def homeVideoContent(self):
  record("home_video")
  return {"list":DATA["home_video"]}
 def categoryContent(self, tid, pg, filter, extend):
  assert pg=="1" and extend=={}
  record("category", tid)
  return {"list":DATA["category_rows"][tid]}
 def searchContent(self, key, quick, pg="1"):
  assert quick is False and pg=="1"
  record("search", key)
  return {"list":DATA["search"]}
 def detailContent(self, ids):
  assert isinstance(ids,list) and len(ids)==1
  record("detail", ids[0])
  return {"list":DATA["details"][ids[0]]}
 def playerContent(self, flag, id, vipFlags):
  assert vipFlags==[]
  record("player", flag, id)
  value=DATA["players"][id]
  if isinstance(value,str): raise LookupError(value)
  return value
'''


def video(vod_id):
    return {'vod_id': vod_id, 'vod_name': 'Fixture ' + vod_id}


def playlist_video(vod_id, lines=3, episodes=2):
    return dict(video(vod_id),
                vod_play_from='$$$'.join('line-%d' % i for i in range(lines)),
                vod_play_url='$$$'.join(
                    '#'.join('E%d$%s/l%d/e%d' % (j, vod_id, i, j) for j in range(episodes))
                    for i in range(lines)))


class LocalHandler(BaseHTTPRequestHandler):
    records = []
    responses = {}
    lock = threading.Lock()

    def log_message(self, *_):
        pass

    def do_GET(self):
        with self.lock:
            self.records.append((self.path, dict(self.headers)))
        status, content_type = 200, 'application/json'
        if self.path in self.responses:
            status, content_type, body = self.responses[self.path]
        elif self.path == '/home':
            body = json.dumps({'class':[{'type_id':'cat-real','type_name':'Fixture'}],
                               'list':[{'vod_id':'home-real','vod_name':'Home'}]}).encode()
        elif self.path == '/category':
            body = b'{"list":[{"vod_id":"category-real","vod_name":"Category"}]}'
        elif self.path == '/search':
            body = b'{"list":[{"vod_id":"search-real","vod_name":"Search"}]}'
        elif self.path.startswith('/detail/'):
            vod_id = self.path.rsplit('/', 1)[1]
            body = json.dumps({'list':[{'vod_id':vod_id,'vod_name':'Detail',
                                'vod_play_from':'line-a$$$line-b',
                                'vod_play_url':'First$opaque$token#Second$second$$$Backup$third'}]}).encode()
        elif self.path == '/player':
            port = self.server.server_address[1]
            body = json.dumps({'parse':0, 'url':'http://127.0.0.1:%s/stream.m3u8' % port,
                               'header':{'X-Fixture':'yes'}}).encode()
        elif self.path == '/stream.m3u8':
            content_type = 'application/vnd.apple.mpegurl'
            body = b'#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:2,\nsegment.ts\n'
        elif self.path == '/large':
            content_type = 'video/mp4'
            body = MP4_HEADER + b'x' * (256 * 1024)
        elif self.path == '/html':
            content_type, body = 'text/html', b'<html>login</html>'
        elif self.path == '/empty':
            content_type, body = 'video/mp4', b''
        elif self.path == '/slow':
            time.sleep(.4)
            content_type, body = 'video/mp4', b'fixture'
        elif self.path.startswith('/status/'):
            status, body = int(self.path.rsplit('/', 1)[1]), b'fixture status'
        else:
            status, body = 404, b'not found'
        try:
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass


class CheckerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), LocalHandler)
        cls.server.daemon_threads = True
        cls.server_thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.server_thread.start()
        cls.origin = 'http://127.0.0.1:%s' % cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.server_thread.join(2)

    def setUp(self):
        with LocalHandler.lock:
            LocalHandler.records.clear()
            LocalHandler.responses.clear()
        real_urlopen = checker.urllib.request.urlopen
        def local_urlopen(request, *args, **kwargs):
            url = request.full_url if hasattr(request, 'full_url') else str(request)
            self.assertIn(checker.urllib.parse.urlsplit(url).hostname,
                          ('127.0.0.1', '::1', 'localhost'), 'non-local fixture request: ' + url)
            return real_urlopen(request, *args, **kwargs)
        guard = patch.object(checker.urllib.request, 'urlopen', side_effect=local_urlopen)
        guard.start()
        self.addCleanup(guard.stop)

    def run_traced(self, src, **kwargs):
        with tempfile.TemporaryDirectory() as folder:
            trace_path = Path(folder) / 'calls.jsonl'
            prefix = 'import json\nTRACE_PATH = ' + repr(str(trace_path)) + '\n' + '''
def record(stage, *values):
 with open(TRACE_PATH,"a",encoding="utf-8") as stream:
  stream.write(json.dumps([stage]+list(values),ensure_ascii=False)+"\\n")
'''
            result = self.run_src(prefix + src, directory=folder, **kwargs)
            calls = [json.loads(line) for line in trace_path.read_text().splitlines()] if trace_path.exists() else []
        return result, calls

    def probe_response(self, path, body, content_type='application/octet-stream', status=200, headers=None, deep_media=False):
        LocalHandler.responses[path] = (status, content_type, body)
        budget = {'media_bytes': 0, 'hls_extra_bytes': 0}
        evidence = checker._stream_probe(
            {'url': self.origin + path, 'header': headers or {}}, 1, 16 * 1024, budget,
            deep_media=deep_media)
        return evidence, budget

    def assert_unverified_decode(self, result):
        self.assertFalse(result['verification_scope']['media_decoding_verified'], result)
        self.assertFalse(result['usability']['media_decoding_verified'], result)
        self.assertTrue(result['usability']['sampled_not_exhaustive'], result)
        self.assertFalse(result['verification_scope']['hls_segments_requested'], result)
        if result['usability']['state'] in ('可用', '部分可用'):
            self.assertTrue(result['coverage']['playback'], result)
            self.assertTrue(result['verification_scope']['media_http_response_verified'], result)
            self.assertTrue(result['usability']['media_http_verified'], result)
            self.assertIn('解码未验证', result['usability']['reason'])

    def run_src(self, src=GOOD, mode='full', timeout=1, playback=False, keyword='demo',
                isolated=False, directory=None, deep_media=False):
        def execute(folder):
            path = Path(folder) / 'demo.py'
            path.write_text(src, encoding='utf-8')
            args = [str(path), path.name, '', keyword, mode, timeout, playback, deep_media]
            if isolated:
                # Timed-out modules/daemons belong to a disposable worker only.
                code = ("import importlib.util,json,sys; "
                        "s=importlib.util.spec_from_file_location('checker',sys.argv[1]); "
                        "m=importlib.util.module_from_spec(s); s.loader.exec_module(m); "
                        "print(m.run_file(*json.loads(sys.stdin.read())))")
                child = subprocess.run([sys.executable, '-B', '-c', code, str(KERNEL)],
                                       input=json.dumps(args), text=True, capture_output=True,
                                       timeout=5)
                self.assertEqual(child.returncode, 0, child.stderr)
                return json.loads(child.stdout)
            return json.loads(checker.run_file(*args))
        if directory is not None:
            return execute(directory)
        with tempfile.TemporaryDirectory() as folder:
            return execute(folder)

    def stages(self, result, stage):
        return [item for item in result['checks'] if item['stage'] == stage]

    def test_full_real_player_chain_and_ui_keys(self):
        result = self.run_src()
        self.assertEqual(result['status'], '通过', result)
        self.assertTrue(all(result['coverage'][name] for name in checker.FULL_REQUIRED), result)
        self.assertFalse(result['coverage']['categoryContent'], result)
        self.assertEqual(result['optional_checks']['categoryContent']['status'], '未验证')
        self.assertEqual(self.stages(result, 'playerContent')[0]['status'], '通过')
        for item in result['checks']:
            self.assertEqual(item['stage'], item['step'])
            self.assertIsInstance(item['ms'], int)
        self.assertFalse(result['coverage']['playback'])

    def test_home_and_category_samples_each_reach_detail(self):
        for origin, key in [('首页', 'home-real'), ('分类', 'category-real')]:
            with self.subTest(origin=origin):
                src = GOOD + '''
_original_detail=Spider.detailContent
Spider.detailContent=lambda self,ids: _original_detail(self,ids) if ids==[EXPECTED] else {"list":[]}
'''.replace('EXPECTED', repr(key))
                result = self.run_src(src)
                self.assertTrue(result['coverage']['playerContent'], result)
                self.assertIn(origin, self.stages(result, '样本串联')[0]['detail'])

    def test_home_video_is_real_sample_fallback(self):
        src = GOOD + '''
Spider.homeVideoContent=lambda self: {"list":[{"vod_id":"video-real","vod_name":"Video"}]}
_original_detail=Spider.detailContent
Spider.detailContent=lambda self,ids: _original_detail(self,ids) if ids==["video-real"] else {"list":[]}
'''
        result = self.run_src(src)
        self.assertTrue(result['coverage']['playerContent'], result)
        self.assertIn('首页推荐', self.stages(result, '样本串联')[0]['detail'])

    def test_invalid_normal_values_are_errors(self):
        for expression in ('None', '[]', '42', '"bad json"', '\'"text"\'', '\'[]\'', '{}'):
            with self.subTest(expression=expression):
                result = self.run_src(GOOD + '\nSpider.homeContent=lambda self,filter=False: ' + expression, 'quick')
                self.assertEqual(result['category'], '接口异常', result)
                self.assertFalse(result['coverage']['homeContent'])

    def test_invalid_structures_all_stages(self):
        bad = {
            'homeContent':'{"class":"wrong","list":[]}',
            'homeVideoContent':'{"list":"wrong"}',
            'categoryContent':'{"list":[{"vod_name":"missing id"}]}',
            'searchContent':'{"list":[1]}',
            'detailContent':'{"list":[{"vod_id":"x","vod_name":"x","vod_play_from":"a$$$b","vod_play_url":"one$id"}]}',
            'playerContent':'{"parse":0,"url":"https://example.invalid/a","header":[]}',
        }
        for method, expression in bad.items():
            with self.subTest(method=method):
                src = GOOD + '\nSpider.%s=lambda *args,**kw: %s' % (method, expression)
                if method == 'categoryContent':
                    src += '\nSpider.homeContent=lambda self,filter=False: {"class":[{"type_id":"category-real","type_name":"Fixture"}],"list":[]}\n'
                result = self.run_src(src)
                if method == 'searchContent':
                    self.assertEqual(result['category'], '运行通过', result)
                    self.assertEqual(result['optional_checks'][method]['status'], '异常')
                    self.assertTrue(any(item['status']=='警告' for item in self.stages(result, method)), result)
                elif method == 'categoryContent':
                    self.assertEqual(result['category'], '接口异常', result)
                    self.assertTrue(any(row['stage']==method and row['category']=='接口异常'
                                        for row in result['diagnostics']), result)
                    self.assertFalse(result['coverage'][method])
                    self.assertEqual(result['status'], '部分', result)
                else:
                    self.assertEqual(result['category'], '接口异常', result)
                    expected = '失效'
                    self.assertTrue(any(item['status']==expected for item in self.stages(result, method)), result)
                    self.assertTrue(any(row['stage']==method and row['category']=='接口异常'
                                        for row in result['diagnostics']), result)
                    self.assertFalse(result['coverage'][method])
                    self.assertNotEqual(result['status'], '通过')

    def test_player_url_and_flags_are_validated(self):
        for expression in ('{"url":"https://a.invalid"}',
                           '{"parse":2,"url":"https://a.invalid"}',
                           '{"parse":0.0,"url":"https://a.invalid"}',
                           '{"parse":0,"url":"garbage"}',
                           '{"parse":0,"url":"http:///missing-host"}',
                           '{"parse":0,"url":"https://a.invalid","header":{"X":"a\\nb"}}'):
            with self.subTest(expression=expression):
                result = self.run_src(GOOD + '\nSpider.playerContent=lambda *a: ' + expression)
                self.assertEqual(result['category'], '接口异常', result)

    def test_player_header_accepts_shell_json_object_string(self):
        result = checker._player({
            'parse': 0, 'jx': 0, 'url': 'https://media.invalid/a.m3u8',
            'header': '{"Referer":"https://site.invalid/","User-Agent":"fixture"}'})
        self.assertEqual(result['header'], {
            'Referer': 'https://site.invalid/', 'User-Agent': 'fixture'})
        with self.assertRaises(checker._SchemaError):
            checker._player({'parse': 0, 'url': 'https://media.invalid/a', 'header': '{bad'})

    def test_261_listing_metadata_warnings_preserve_only_real_ids(self):
        home = checker._listing({
            'class': [{'type_id': 'real-category-id'},
                      {'type_id': 'second-real-category', 'type_name': ''}],
            'list': [{'vod_id': 'real-home-id'},
                     {'vod_id': 'second-real-home-id', 'vod_name': ''}],
            'limit': 'unknown', 'total': None}, home=True)
        self.assertEqual([row['type_name'] for row in home['class']], ['', ''])
        self.assertEqual([row['vod_name'] for row in home['list']], ['', ''])
        self.assertEqual([row['vod_id'] for row in home['list']],
                         ['real-home-id', 'second-real-home-id'])
        warning_fields = {row['field'] for row in home['_warnings']}
        self.assertTrue({'type_name', 'vod_name', 'limit', 'total'} <= warning_fields)

        detail = checker._detail({'list': [{
            'vod_id': 'real-detail-id',
            'vod_play_from': 'empty-line$$$working',
            'vod_play_url': '$$$Episode$real-play-id#NoDollar#EmptyPlayId$#$second-real-play-id'}],
            'page': 'page-one', 'pagecount': -1})
        row = detail['list'][0]
        self.assertEqual(row['vod_id'], 'real-detail-id')
        self.assertEqual(row['vod_name'], '')
        self.assertEqual(checker._play_samples(row),
                         [('working', 'real-play-id'), ('working', 'second-real-play-id')])
        detail_fields = {item['field'] for item in detail['_warnings']}
        self.assertTrue({'vod_name', 'vod_play_url', 'page', 'pagecount'} <= detail_fields)
        self.assertLessEqual(len(detail['_warnings']), 12)
        self.assertNotIn('invented', json.dumps(detail))

    def test_261_structural_listing_errors_remain_strict(self):
        for value in ({'list': 'wronglist'},
                      {'list': [{'vod_name': 'display field cannot replace id'}]},
                      {'list': [{'vod_id': 'real-id', 'vod_name': 'n' * 8193}]}):
            with self.subTest(value=repr(value)[:60]), self.assertRaises(checker._SchemaError):
                checker._listing(value)
        with self.assertRaises(checker._SchemaError):
            checker._detail({'list': [{'vod_id': 'real-id', 'vod_play_from': 'a$$$b',
                                       'vod_play_url': 'E$real-play'}]})

    def test_261_stream_probe_records_bounded_structured_evidence_without_url(self):
        evidence, budget = self.probe_response(
            '/structured.m3u8', b'#EXTM3U\n#EXTINF:2,\nsegment.ts\n',
            'application/vnd.apple.mpegurl; charset=utf-8',
            headers={'Referer': 'https://referer.invalid/path?value=private-ref',
                     'Origin': 'https://origin.invalid', 'Cookie': 'private-cookie-value',
                     'X-Private': 'private-custom-value'})
        self.assertIn('HTTP 200', evidence)
        self.assertEqual(len(budget['http_probes']), 1)
        probe = budget['http_probes'][0]
        self.assertEqual(probe['http_status'], 200)
        self.assertEqual(probe['content_type'], 'application/vnd.apple.mpegurl')
        self.assertEqual(probe['container'], 'hls_manifest')
        self.assertEqual(probe['bytes_read'], len(b'#EXTM3U\n#EXTINF:2,\nsegment.ts\n'))
        self.assertTrue(probe['valid'])
        self.assertEqual(probe['error_kind'], '')
        self.assertEqual(probe['request_header_presence'], {
            'referer': True, 'origin': True, 'user-agent': True, 'cookie': True, 'range': True})
        evidence_json = json.dumps(budget)
        self.assertNotIn(self.origin, evidence_json)
        for private_value in ('private-ref', 'private-cookie-value', 'private-custom-value', 'X-Private'):
            self.assertNotIn(private_value, evidence_json)

        LocalHandler.responses['/structured-invalid'] = (200, 'text/html; charset=utf-8', b'<html>login</html>')
        with self.assertRaises(checker._SchemaError):
            checker._stream_probe({'url': self.origin + '/structured-invalid', 'header': {}},
                                  1, 16 * 1024, {'media_bytes': 0})
        invalid = checker._stream_probe
        # Failed probes are retained by the caller's budget, without the requested URL.
        budget = {'media_bytes': 0}
        with self.assertRaises(checker._SchemaError):
            invalid({'url': self.origin + '/structured-invalid', 'header': {}},
                    1, 16 * 1024, budget)
        self.assertEqual(budget['http_probes'][0]['http_status'], 200)
        self.assertEqual(budget['http_probes'][0]['content_type'], 'text/html')
        self.assertFalse(budget['http_probes'][0]['valid'])
        self.assertEqual(budget['http_probes'][0]['error_kind'], 'invalid_media')
        self.assertNotIn(self.origin, json.dumps(budget))

    def test_264_opt_in_hls_segment_probe_is_bounded_and_redacted(self):
        LocalHandler.responses['/segment.ts'] = (200, 'video/mp2t', b'\x47' + b'fixture-segment' * 3000)
        body = b'#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:2,\nsegment.ts\n'
        evidence, budget = self.probe_response(
            '/deep.m3u8', body, 'application/vnd.apple.mpegurl',
            headers={'Referer': 'https://referer.invalid/private', 'Cookie': 'hidden-cookie'},
            deep_media=True)
        self.assertIn('未验证解码', evidence)
        self.assertTrue(budget['http_probes'][0]['hls_segment_requested'])
        self.assertTrue(budget['http_probes'][0]['hls_segment_valid'])
        self.assertEqual(budget['http_probes'][0]['hls_segment_http_status'], 200)
        self.assertLessEqual(budget['http_probes'][0]['hls_segment_bytes_read'], checker.MAX_HLS_SEGMENT_READ)
        self.assertLessEqual(budget['hls_extra_bytes'], checker.MAX_HLS_EXTRA_BYTES)
        self.assertEqual([path for path, _ in LocalHandler.records], ['/deep.m3u8', '/segment.ts'])
        encoded = json.dumps(budget)
        for secret in (self.origin, 'referer.invalid/private', 'hidden-cookie', 'segment.ts'):
            self.assertNotIn(secret, encoded)

    def test_264_opt_in_hls_master_fetches_only_one_child_playlist_and_segment(self):
        LocalHandler.responses['/master.m3u8'] = (200, 'application/vnd.apple.mpegurl',
            b'#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=12345\nchild/index.m3u8\n')
        LocalHandler.responses['/child/index.m3u8'] = (200, 'application/vnd.apple.mpegurl',
            b'#EXTM3U\n#EXTINF:2,\n../segment.ts\n#EXTINF:2,\n../second.ts\n')
        LocalHandler.responses['/segment.ts'] = (206, 'video/mp2t', b'\x47' * 4096)
        _, budget = self.probe_response('/master.m3u8', LocalHandler.responses['/master.m3u8'][2],
                                         'application/vnd.apple.mpegurl', deep_media=True)
        self.assertTrue(budget['http_probes'][0]['hls_segment_valid'])
        self.assertEqual([path for path, _ in LocalHandler.records],
                         ['/master.m3u8', '/child/index.m3u8', '/segment.ts'])
        self.assertLessEqual(budget['hls_extra_bytes'], checker.MAX_HLS_EXTRA_BYTES)

    def test_264_full_deep_mode_probes_one_hls_segment_and_keeps_decode_host_owned(self):
        LocalHandler.responses['/segment.ts'] = (200, 'video/mp2t', b'\\x47' * 4096)
        result = self.run_src(GOOD.replace('https://media.invalid/fixture.m3u8',
                                            self.origin + '/stream.m3u8'),
                              playback=True, deep_media=True)
        self.assertEqual(result['status'], '通过', result)
        self.assertTrue(result['deep_media_requested'])
        self.assertTrue(result['sampling']['hls_segments_requested'])
        self.assertTrue(result['verification_scope']['hls_segments_requested'])
        self.assertTrue(result['verification_scope']['hls_segment_http_verified'])
        self.assertFalse(result['verification_scope']['media_decoding_verified'])
        self.assertEqual([path for path, _ in LocalHandler.records], ['/stream.m3u8', '/segment.ts'])
        candidate = result['_media_decode_candidate']
        self.assertEqual(candidate['url'], self.origin + '/stream.m3u8')
        self.assertNotIn('deep_media_validation', result)  # Android worker owns native decode evidence.

    def test_261_media_preheat_accepts_missing_detail_name_and_skips_category(self):
        detail = {'vod_id': 'home-real', 'vod_play_from': 'empty-line$$$working',
                  'vod_play_url': '$$$Episode$real-play-id#NoDollar#EmptyPlayId$#$second-play-id'}
        src = scenario_source(
            home=[video('home-real')],
            categories=[{'type_id': 'real-category', 'type_name': 'Fixture'}],
            category_rows={'real-category': [video('category-real')]},
            details={'home-real': [detail]},
            players={'real-play-id': {'parse': 0, 'url': self.origin + '/stream.m3u8'}})
        result, calls = self.run_traced(src, keyword='', playback=True)
        self.assertTrue(result['coverage']['playback'], result)
        self.assertEqual(result['usability']['state'], '可用', result)
        self.assertEqual(result['usability']['reason_code'], 'media_http_verified')
        self.assertEqual(result['sampling']['categories_attempted'], 0)
        self.assertEqual([item for item in calls if item[0] == 'category'], [])
        self.assertEqual(result['optional_checks']['categoryContent']['status'], '未验证')
        self.assertNotIn('categoryContent', result['usability']['partial_features'])
        warnings = result['compatibility_warnings']
        self.assertLessEqual(len(warnings), 24)
        self.assertTrue(any(item['stage'] == 'detailContent' and item['field'] == 'vod_name'
                            for item in warnings), result)
        self.assertTrue(any(item['stage'] == 'detailContent' and item['field'] == 'vod_play_url'
                            for item in warnings), result)
        self.assertNotIn(self.origin, json.dumps(warnings))
        self.assertNotIn('开启媒体探测', result['next_action'])
        self.assert_unverified_decode(result)

    def test_261_empty_home_warmup_keeps_category_recovery_and_caps_preheat(self):
        home = [video('home-%d' % index) for index in range(5)]
        category = [video('category-real')]
        details = {row['vod_id']: [] for row in home}
        details['category-real'] = [playlist_video('category-real', 1, 1)]
        src = scenario_source(home=home, categories=[{'type_id': 'real-category', 'type_name': 'Fixture'}],
                              category_rows={'real-category': category}, details=details,
                              players={'category-real/l0/e0': {'parse': 0,
                                                               'url': self.origin + '/stream.m3u8'}})
        result, calls = self.run_traced(src, keyword='', playback=True)
        detail_ids = [row[1] for row in calls if row[0] == 'detail']
        self.assertEqual(detail_ids[:2], ['home-0', 'home-1'])
        self.assertIn('category', [row[0] for row in calls])
        self.assertIn('category-real', detail_ids)
        self.assertTrue(result['coverage']['playback'], result)
        self.assertLessEqual(result['sampling']['details_attempted'], checker.MAX_DETAIL_SAMPLES)
        self.assertEqual(result['usability']['state'], '可用', result)
        self.assertEqual(result['usability']['reason_code'], 'media_http_verified')
        self.assert_unverified_decode(result)

    def test_262_environment_preflight_does_not_execute_dynamic_dependencies(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source_marker = root / 'source-ran.txt'
            dependency_marker = root / 'dependency-ran.txt'
            source = '''
from pathlib import Path
Path(%r).write_text("source ran")
class Spider:
 def getDependence(self):
  return Path(%r).write_text("dependency ran")
''' % (str(source_marker), str(dependency_marker))
            facts = checker._source_environment(__import__('ast').parse(source), str(root / 'demo.py'))
            self.assertTrue(facts['getDependence_available'])
            self.assertTrue(facts['getDependence_is_dynamic'])
            self.assertEqual(facts['getDependence_declared'], [])
            self.assertFalse(source_marker.exists())
            self.assertFalse(dependency_marker.exists())

    def test_262_environment_preflight_lists_imports_and_getdependence_without_execution(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            marker = root / 'companion-ran.txt'
            (root / 'local_companion.py').write_text(
                'from pathlib import Path\nPath(%r).write_text("ran")\n' % str(marker), encoding='utf-8')
            source = '''
import json
import local_companion
import sourcecheck_missing_requirement_fixture
from base.spider import Spider
class Spider:
 def getDependence(self):
  return [{"name":"shell-parser-fixture", "url":"https://fixture.invalid/dependency.jar"}]
'''
            tree = __import__('ast').parse(source)
            facts = checker._source_environment(tree, str(root / 'demo.py'))
            self.assertFalse(marker.exists(), 'static preflight must not import or execute companion modules')
        states = {row['module']: row['state'] for row in facts['imports']}
        self.assertEqual(states['json'], 'stdlib')
        self.assertEqual(states['local_companion'], 'companion')
        self.assertEqual(states['sourcecheck_missing_requirement_fixture'], 'unresolved_candidate')
        self.assertIn('base', facts['unresolved_import_candidates'])
        self.assertEqual(facts['python_version'], '%d.%d' % __import__('sys').version_info[:2])
        self.assertTrue(facts['getDependence_available'])
        self.assertEqual(facts['getDependence_declared'], [{'name':'shell-parser-fixture','kind':'declared'}])
        self.assertNotIn('fixture.invalid', json.dumps(facts))
        self.assertFalse(marker.exists(), 'static preflight must not import or execute companion modules')
        report = self.run_src(GOOD, keyword='', playback=False)
        self.assertIn('environment_requirements', report)
        self.assertRegex(report['environment_requirements']['python_version'], r'^\d+\.\d+$')
        self.assertTrue(report['environment_requirements']['import_scan_complete'])

    def test_262_environment_preflight_omits_dependency_urls_in_all_literal_forms(self):
        secret_url = 'https://fixture.invalid/parser.jar?token=fixture-secret'
        for declaration in (secret_url, [secret_url, 'named-helper'],
                            [{'name': secret_url}, {'name': 'named-helper', 'url': secret_url}]):
            with self.subTest(declaration=type(declaration).__name__):
                source = 'class Spider:\n def getDependence(self):\n  return %r\n' % declaration
                facts = checker._source_environment(__import__('ast').parse(source), 'fixture.py')
                encoded = json.dumps(facts)
                self.assertNotIn('fixture.invalid', encoded)
                self.assertNotIn('fixture-secret', encoded)
                self.assertIn('<dependency-url>', encoded)
                if isinstance(declaration, list):
                    self.assertIn('named-helper', encoded)

    def test_262_empty_category_samples_remain_pending_not_suspected(self):
        categories = [{'type_id': 'empty-%d' % index, 'type_name': 'Category %d' % index}
                     for index in range(5)]
        src = scenario_source(home=[], categories=categories,
                              category_rows={row['type_id']: [] for row in categories})
        result, calls = self.run_traced(src, keyword='', playback=True)
        self.assertEqual([row for row in calls if row[0] == 'category'],
                         [['category', 'empty-0'], ['category', 'empty-1'], ['category', 'empty-2']])
        self.assertEqual(result['sampling']['categories_attempted'], 3)
        self.assertEqual(result['sampling']['details_attempted'], 0)
        stop = next(row for row in result['sampling']['stop_reasons'] if row['stage'] == 'categoryContent')
        self.assertEqual(stop['attempts'], 3)
        self.assertEqual(stop['cause'].split(':', 1)[0], '空结果')
        self.assertEqual(result['usability']['state'], '待验证', result)
        self.assertEqual(result['usability']['reason_code'], 'no_category_results')
        self.assertIn('分类', result['usability']['reason'])
        self.assertFalse(result['coverage']['playback'])
        self.assert_unverified_decode(result)

    def test_262_empty_category_does_not_mask_other_repeated_failures(self):
        empty = {'stage': 'categoryContent', 'origin': '', 'attempts': 3,
                 'cause': '空结果:candidate/list:fixture'}
        cases = [('detailContent', 'detail_repeated_failure'),
                 ('playerContent', 'player_repeated_failure'),
                 ('playback', 'media_repeated_failure'),
                 ('categoryContent', 'category_repeated_failure')]
        for stage, reason_code in cases:
            failure = {'stage': stage, 'origin': '搜索', 'attempts': 3,
                       'cause': '接口异常:_SchemaError:fixture'}
            for stops in ([empty, failure], [failure, empty]):
                with self.subTest(stage=stage, empty_first=stops[0] is empty):
                    result = {'coverage': {'init': True, 'homeContent': True},
                              'sampling': {'stop_reasons': stops, 'details_attempted': 3,
                                           'players_attempted': 3, 'media_attempted': 0},
                              'checks': [], 'diagnostics': [], 'mode': 'full',
                              'verification_scope': {'media_decoding_verified': False}}
                    checker._usability(result)
                    self.assertEqual(result['usability']['state'], '疑似失效', result)
                    self.assertEqual(result['usability']['reason_code'], reason_code, result)
                    self.assertNotIn('尚未执行详情/播放', result['next_action'])
                    self.assert_unverified_decode(result)

    def test_261_three_consecutive_media_failures_stop_stage_but_allow_search_recovery(self):
        videos = [video('home-%d' % index) for index in range(4)]
        details = {row['vod_id']: [playlist_video(row['vod_id'], 1, 1)] for row in videos}
        players = {}
        for index in range(4):
            path = '/repeated-html/%d' % index
            LocalHandler.responses[path] = (200, 'text/html; charset=utf-8', b'<html>fixture</html>')
            players['home-%d/l0/e0' % index] = {'parse': 0, 'url': self.origin + path}
        src = scenario_source(home=videos, search=[video('search-real')], details=details,
                              players=players)
        result, calls = self.run_traced(src, keyword='fixture-keyword', playback=True)
        stops = result['sampling']['stop_reasons']
        self.assertTrue(any(row['stage'] == 'playback' and row['attempts'] == 3
                            and row['origin'] == '首页' and row['cause'] for row in stops), result)
        self.assertEqual(result['sampling']['media_attempted'], 3)
        self.assertEqual([row for row in calls if row[0] == 'search'],
                         [['search', 'fixture-keyword']])
        self.assertEqual(result['usability']['state'], '疑似失效', result)
        self.assertEqual(result['usability']['reason_code'], 'media_repeated_failure')
        self.assertIn('已测详情', result['usability']['reason'])
        self.assert_unverified_decode(result)

    def test_261_access_restricted_and_reason_codes_are_specific(self):
        for code, state, reason_code in ((403, '环境异常', 'access_restricted'),
                                         (401, '需配置', 'config_required'),
                                         (407, '需配置', 'config_required')):
            with self.subTest(http_status=code):
                src = GOOD.replace('https://media.invalid/fixture.m3u8',
                                   self.origin + '/status/%d' % code)
                result = self.run_src(src, playback=True)
                self.assertEqual(result['usability']['state'], state, result)
                self.assertEqual(result['usability']['reason_code'], reason_code, result)
                if code == 403:
                    self.assertNotIn('账号', result['usability']['reason'])
                    self.assertEqual(result['category'], '媒体访问受限', result)
                    playback = next(row for row in result['checks'] if row['stage'] == 'playback')
                    self.assertEqual(playback['category'], '媒体访问受限', result)
                    self.assertEqual(playback['status'], '环境异常', result)
                    self.assertIn('媒体 HTTP 403 访问受限', playback['detail'])
                    self.assertNotIn('需配置/登录', playback['detail'])
                    probe = result['sampling']['http_probes'][0]
                    self.assertEqual(probe['request_header_presence'], {
                        'referer': False, 'origin': False, 'user-agent': True,
                        'cookie': False, 'range': True})
                    self.assertIn('Referer/User-Agent', result['next_action'])
                self.assert_unverified_decode(result)

    def test_263_base_shim_matches_four_shell_constructor_contract(self):
        src = ('from base.spider import Spider as Base\n' +
               GOOD.replace('class Spider:',
                            'class Spider(Base):\n def __init__(self):\n  super().__init__()\n  assert self.extend == ""'))
        result = self.run_src(src)
        self.assertEqual(result['status'], '通过', result)
        self.assertEqual(result['category'], '运行通过', result)
        self.assertTrue(result['base_shim_used'])
        self.assertIn('BaseSpider', self.stages(result, 'base兼容')[0]['detail'])

        bad = ('from base.spider import Spider as Base\n'
               'class Spider(Base):\n'
               ' def __init__(self): super().__init__("fixture")\n')
        result = self.run_src(bad)
        self.assertEqual(result['status'], '环境异常', result)
        self.assertEqual(result['category'], 'base_compatibility', result)
        self.assertEqual(result['usability']['state'], '环境异常', result)
        self.assertEqual(result['usability']['reason_code'], 'base_compatibility', result)
        self.assertEqual(self.stages(result, '模块加载')[0]['status'], '环境异常')
        self.assertIn('仅接受 self', result['first_failure']['message'])
        self.assertIn('init(extend)', result['next_action'])
        self.assertTrue(self.stages(result, 'base兼容'))
        self.assertNotIn('疑似', result['usability']['reason'])
        self.assertIn('模拟', result['evidence'])

    def test_261_missing_metadata_is_warned_but_does_not_forge_identifiers(self):
        src = 'import urllib.request\nHOST=' + repr(self.origin) + '\n' + GOOD + '''
Spider.homeContent=lambda self,filter=False: {
 "class":[{"type_id":"real-category"}], "list":[],
 "limit":"not-a-number", "total":None}
Spider.homeVideoContent=lambda self: {"list":[]}
Spider.categoryContent=lambda *a,**k: {
 "list":[{"vod_id":"real-category-video"}], "pagecount":"many"}
Spider.detailContent=lambda self,ids: {"list":[{
 "vod_id":ids[0], "vod_play_from":"line", "vod_play_url":"Episode$real-play"}],
 "limit":"unknown"}
Spider.playerContent=lambda *a: {"parse":0,"url":HOST+"/stream.m3u8"}
'''
        result = self.run_src(src, keyword='', playback=True)
        self.assertTrue(result['coverage']['homeContent'], result)
        self.assertTrue(result['coverage']['categoryContent'], result)
        self.assertTrue(result['coverage']['detailContent'], result)
        self.assertTrue(result['coverage']['playback'], result)
        fields = {(row['stage'], row['field']) for row in result['compatibility_warnings']}
        self.assertTrue({('homeContent', 'type_name'), ('homeContent', 'limit'),
                         ('homeContent', 'total'), ('categoryContent', 'vod_name'),
                         ('categoryContent', 'pagecount'), ('detailContent', 'vod_name'),
                         ('detailContent', 'limit')} <= fields, result)
        self.assertLessEqual(len(result['compatibility_warnings']), 24)
        self.assertNotIn(self.origin, json.dumps(result['compatibility_warnings']))

    def test_legacy_empty_fixture_does_not_pass(self):
        legacy = """
from base.spider import Spider
class Spider(Spider):
 def init(self, extend=""): self.extend=extend
 def getName(self): return "demo"
 def homeContent(self, filter=False): return {"class":[{"type_id":"1"}], "list":[]}
 def categoryContent(self, tid, pg, filter, extend): return {"list":[]}
 def detailContent(self, ids): return {"list":[]}
 def searchContent(self, key, quick, pg="1"): return {"list":[]}
 def playerContent(self, flag, id, vipFlags): return {"parse":0,"jx":0,"url":"https://media.invalid/a.m3u8","header":{}}
"""
        result = self.run_src(legacy)
        self.assertNotEqual(result['status'], '通过', result)
        self.assertEqual(result['category'], '接口未覆盖', result)
        self.assertEqual(result['usability']['state'], '待验证', result)
        self.assertFalse(result['coverage']['playerContent'])

    def test_detail_can_use_later_playable_row(self):
        src = GOOD + """
_original_detail=Spider.detailContent
def detail(self,ids):
 value=_original_detail(self,ids)
 value['list'].insert(0,{'vod_id':ids[0], 'vod_name':'No playlist'})
 return value
Spider.detailContent=detail
"""
        result = self.run_src(src)
        self.assertEqual(result['status'], '通过', result)
        self.assertTrue(result['coverage']['playerContent'])

    def test_empty_data_never_full_passes_or_invents_ids(self):
        src = GOOD + '''
Spider.homeContent=lambda self,filter=False: {"class":[],"list":[]}
Spider.categoryContent=lambda *a: (_ for _ in ()).throw(AssertionError("invented category"))
Spider.searchContent=lambda *a: {"list":[]}
Spider.detailContent=lambda *a: (_ for _ in ()).throw(AssertionError("invented detail"))
Spider.playerContent=lambda *a: (_ for _ in ()).throw(AssertionError("invented player"))
'''
        result = self.run_src(src)
        self.assertEqual(result['category'], '接口未覆盖', result)
        for method in ('homeContent','searchContent','categoryContent','detailContent','playerContent'):
            self.assertFalse(result['coverage'][method], result)
        self.assertTrue(self.stages(result, 'detailContent'))

    def test_missing_search_keyword_skips_optional_search(self):
        src = GOOD + '\nSpider.searchContent=lambda *a,**k: (_ for _ in ()).throw(AssertionError("search must be skipped"))'
        result = self.run_src(src, keyword='')
        self.assertEqual(result['status'], '通过', result)
        self.assertFalse(result['coverage']['searchContent'])
        self.assertTrue(result['coverage']['playerContent'])
        self.assertNotIn('searchContent', result['uncovered_required'])
        self.assertEqual(result['optional_checks']['searchContent']['status'], '未验证')
        self.assertIn('searchContent 单独标记为未验证', result['assessment'])
        self.assertIn('未提供站点专属搜索词', self.stages(result, 'searchContent')[0]['detail'])

    def test_no_playlists_or_empty_detail_is_uncovered(self):
        for expression in ('{"list":[]}', '{"list":[{"vod_id":"x","vod_name":"x"}]}'):
            result = self.run_src(GOOD + '\nSpider.detailContent=lambda *a: ' + expression)
            self.assertEqual(result['category'], '接口未覆盖', result)
            self.assertFalse(result['coverage']['playerContent'])

    def test_quick_and_static_report_honest_scope(self):
        quick = self.run_src()
        self.assertEqual(quick['status'], '通过', quick)
        quick = self.run_src(mode='quick', playback=True)
        self.assertEqual(quick['status'], '快速通过', quick)
        self.assertFalse(quick['coverage']['playerContent'])
        src = 'raise RuntimeError("do not import")\n' + GOOD
        static = self.run_src(src, mode='static')
        self.assertEqual(static['status'], '静态通过', static)
        self.assertFalse(any(static['coverage'].values()))
        self.assertIn('未导入', static['evidence'])

    def test_syntax_error_and_missing_spider(self):
        result = self.run_src('class Spider(:\n pass\n')
        self.assertEqual(result['category'], '代码异常', result)
        self.assertIn('语法错误', result['detail'])
        result = self.run_src('class NotASpider: pass')
        self.assertEqual((result['status'],result['category']), ('需确认','非Spider源'))

    def test_missing_dependency_configuration_network_and_code(self):
        cases = [
            ('import sourcecheck_missing_dep_xyz\n' + GOOD, '缺依赖'),
            (GOOD+'\nSpider.init=lambda *a: (_ for _ in ()).throw(ValueError("missing token config"))', '需配置/登录'),
            (GOOD+'\nSpider.homeContent=lambda *a,**k: (_ for _ in ()).throw(TimeoutError("connect timed out"))', '网络异常'),
            (GOOD+'\nSpider.homeContent=lambda *a,**k: missing_token_variable', '代码异常'),
        ]
        for src, category in cases:
            with self.subTest(category=category):
                result = self.run_src(src)
                self.assertEqual(result['category'], category, result)

    def test_init_failure_stops_content_but_destroy_is_reported(self):
        src = GOOD + '''
Spider.init=lambda *a: (_ for _ in ()).throw(ValueError("missing token"))
Spider.homeContent=lambda *a: (_ for _ in ()).throw(AssertionError("not called"))
Spider.destroy=lambda *a: (_ for _ in ()).throw(RuntimeError("destroy fixture"))
'''
        result = self.run_src(src)
        self.assertEqual(result['category'], '需配置/登录', result)
        self.assertIn('destroy fixture', result['detail'])
        self.assertEqual(self.stages(result, 'homeContent')[0]['status'], '未覆盖')

    def test_inherited_real_methods_count_but_shim_never_passes(self):
        src = GOOD.replace('class Spider:', 'class Parent:') + '\nclass Spider(Parent): pass\n'
        result = self.run_src(src)
        self.assertEqual(result['status'], '通过', result)
        result = self.run_src('from base.spider import Spider as Base\nclass Spider(Base): pass')
        self.assertEqual(result['category'], '接口未覆盖', result)
        self.assertFalse(any(result['coverage'].values()))
        self.assertTrue(self.stages(result, 'base兼容'))

    def test_base_shim_restores_modules(self):
        before = {key:sys.modules.get(key) for key in ('base','base.spider')}
        self.run_src('from base.spider import Spider as Base\n' + GOOD.replace('class Spider:', 'class Spider(Base):'))
        self.assertEqual(before, {key:sys.modules.get(key) for key in before})

    def test_socket_default_timeout_is_restored_after_normal_run(self):
        before = socket.getdefaulttimeout()
        result = self.run_src(mode='quick')
        self.assertEqual(result['status'], '快速通过', result)
        self.assertEqual(socket.getdefaulttimeout(), before)

    def test_raw_socket_block_obeys_step_deadline_and_requires_cleanup(self):
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(('127.0.0.1', 0))
        listener.listen(1)
        listener.settimeout(2)
        port = listener.getsockname()[1]
        accepted = threading.Event()
        def hold_connection():
            try:
                conn, _ = listener.accept()
                accepted.set()
                try:
                    conn.recv(1)
                except OSError:
                    pass
                finally:
                    conn.close()
            except OSError:
                pass
            finally:
                listener.close()
        server = threading.Thread(target=hold_connection, daemon=True)
        server.start()
        src = GOOD + '\nimport socket\n' + '''
def blocked(self, filter=False):
 sock=socket.socket(socket.AF_INET,socket.SOCK_STREAM)
 try:
  sock.connect(('127.0.0.1',PORT))
  sock.recv(1)
 finally:
  sock.close()
Spider.homeContent=blocked
'''.replace('PORT', str(port))
        began = time.monotonic()
        try:
            result = self.run_src(src, mode='quick', timeout=.5, isolated=True)
        finally:
            listener.close()
        elapsed = time.monotonic() - began
        self.assertTrue(accepted.is_set())
        self.assertLess(elapsed, 1.5, (elapsed, result))
        self.assertEqual(result['category'], '超时', result)
        self.assertTrue(result['worker_cleanup_required'], result)
        self.assertEqual(self.stages(result, 'homeContent')[0]['status'], '超时')
        self.assertEqual(self.stages(result, 'categoryContent')[0]['status'], '未覆盖')

    def test_deadline_for_import_init_home_detail_player_destroy(self):
        for method in ('import', 'init', 'getName', 'homeContent', 'homeVideoContent',
                       'categoryContent', 'searchContent', 'detailContent', 'playerContent', 'destroy'):
            with self.subTest(method=method), tempfile.TemporaryDirectory() as folder:
                marker = Path(folder) / 'after.txt'
                src = 'import time\n' + GOOD
                if method == 'import':
                    src = 'import time\ntime.sleep(.6)\n' + GOOD
                else:
                    src += '\nSpider.%s=lambda *a,**k: time.sleep(.6)\n' % method
                    if method == 'categoryContent':
                        src += '\nSpider.homeContent=lambda self,filter=False: {"class":[{"type_id":"category-timeout-real"}],"list":[]}\n'
                if method != 'destroy':
                    src += '\nSpider.destroy=lambda self: open(%r,"w").write("unexpected")\n' % str(marker)
                began = time.monotonic()
                result = self.run_src(src, timeout=.12, isolated=True, directory=folder)
                self.assertLess(time.monotonic()-began, 2.5)
                if method == 'searchContent':
                    self.assertEqual(result['category'], '运行通过', result)
                    self.assertEqual(result['optional_checks']['searchContent']['status'], '超时')
                else:
                    self.assertEqual(result['category'], '超时', result)
                self.assertTrue(result['worker_cleanup_required'], result)
                self.assertNotEqual(result['category'], '检测器异常')
                self.assertFalse(marker.exists(), result)

    def test_timeout_stops_all_later_calls(self):
        with tempfile.TemporaryDirectory() as folder:
            marker = Path(folder) / 'later.txt'
            src = 'import time\n' + GOOD + '''
Spider.homeContent=lambda *a,**k: time.sleep(1)
Spider.categoryContent=lambda *a,**k: open(MARKER,"w").write("category")
Spider.searchContent=lambda *a,**k: open(MARKER,"w").write("search")
'''.replace('MARKER', repr(str(marker)))
            result = self.run_src(src, timeout=.1, isolated=True, directory=folder)
            self.assertEqual(result['category'], '超时', result)
            self.assertFalse(marker.exists())
            self.assertEqual(self.stages(result, 'searchContent')[0]['status'], '未覆盖')

    def test_each_step_has_its_own_budget(self):
        src = 'import time\n' + GOOD + '''
_original_init=Spider.init
_original_home=Spider.homeContent
Spider.init=lambda self,extend="": (time.sleep(.09),_original_init(self,extend))[1]
Spider.homeContent=lambda self,filter=False: (time.sleep(.09),_original_home(self,filter))[1]
'''
        began = time.monotonic()
        result = self.run_src(src, timeout=.16)
        self.assertEqual(result['status'], '通过', result)
        self.assertGreater(time.monotonic()-began, .16)

    def test_source_total_runtime_budget_cuts_off_cumulative_steps(self):
        src = 'import time\n' + GOOD + '''
Spider.init=lambda self,extend="": time.sleep(.11)
Spider.homeContent=lambda self,filter=False: time.sleep(.11)
'''
        began = time.monotonic()
        with patch.object(checker, 'MAX_SOURCE_RUNTIME_SECONDS', .18):
            result = self.run_src(src, mode='quick', timeout=.5)
        elapsed = time.monotonic() - began
        self.assertLess(elapsed, .6, (elapsed, result))
        self.assertEqual(result['category'], '超时', result)
        self.assertTrue(result['worker_cleanup_required'], result)
        self.assertTrue(self.stages(result, 'homeContent'))
        self.assertEqual(self.stages(result, 'homeContent')[0]['status'], '超时')

    def test_huge_output_is_bounded(self):
        src = GOOD + '\n_original=Spider.homeContent\ndef noisy(self,filter=False):\n print("中"*1000000)\n return _original(self,filter)\nSpider.homeContent=noisy'
        result = self.run_src(src)
        self.assertEqual(result['status'], '通过', result)
        self.assertTrue(result['logs_truncated'])
        self.assertLessEqual(len(result['logs']), checker.MAX_LOG)
        self.assertLess(len(json.dumps(result).encode()), 100*1024)

    def test_oversized_returns_are_rejected(self):
        for expression in ('"x"*600000', '{"list":[{"vod_id":"x","vod_name":"n"}]*1001}'):
            result = self.run_src(GOOD + '\nSpider.searchContent=lambda *a,**kw: ' + expression)
            self.assertEqual(result['category'], '运行通过', result)
            self.assertFalse(result['coverage']['searchContent'])
            self.assertEqual(result['optional_checks']['searchContent']['status'], '异常')
            self.assertTrue(any(d['stage']=='searchContent' and d['category']=='接口异常' for d in result['diagnostics']))

    def test_real_http_source_and_optional_bounded_stream(self):
        src = 'import urllib.request\nHOST=' + repr(self.origin) + '\n' + GOOD + '''
def fetch(path):
 with urllib.request.urlopen(HOST+path,timeout=1) as r: return r.read().decode()
Spider.homeContent=lambda *a,**k: fetch("/home")
Spider.categoryContent=lambda *a,**k: fetch("/category")
Spider.searchContent=lambda *a,**k: fetch("/search")
Spider.detailContent=lambda self,ids: fetch("/detail/"+ids[0])
_original_player=Spider.playerContent
def player(self,flag,id,vipFlags):
 _original_player(self,flag,id,vipFlags)
 return fetch("/player")
Spider.playerContent=player
'''
        result = self.run_src(src, playback=False)
        self.assertEqual(result['status'], '通过', result)
        paths = [path for path,_ in LocalHandler.records]
        self.assertEqual(paths, ['/home','/detail/home-real','/player','/search'])
        LocalHandler.records.clear()
        result = self.run_src(src, playback=True)
        self.assertEqual(result['status'], '通过', result)
        self.assertTrue(result['coverage']['playback'], result)
        paths = [path for path,_ in LocalHandler.records]
        self.assertEqual(paths, ['/home','/detail/home-real','/player','/stream.m3u8','/search'])
        self.assertNotIn('/segment.ts', paths)
        headers = next(headers for path, headers in LocalHandler.records if path=='/stream.m3u8')
        self.assertEqual(headers['Range'], 'bytes=0-16383')
        self.assertEqual(headers['X-Fixture'], 'yes')
        self.assertIn('未验证解码', self.stages(result,'流响应证据')[0]['detail'])

    def test_stream_limited_even_when_server_ignores_range(self):
        src = GOOD + '\nSpider.playerContent=lambda *a: ' + repr({'parse':0,'url':self.origin+'/large'})
        result = self.run_src(src, playback=True)
        self.assertEqual(result['status'], '通过', result)
        self.assertIn('16384 字节', self.stages(result,'流响应证据')[0]['detail'])
        self.assertEqual(result['sampling']['media_bytes'], 16 * 1024)
        self.assertEqual(result['verification_scope']['media_bytes_read'], 16 * 1024)

    def test_stream_parser_and_non_http_are_uncovered(self):
        for player in ({'parse':1,'url':self.origin+'/html'},
                       {'parse':0,'jx':1,'url':self.origin+'/html'},
                       {'parse':0,'url':'magnet:?xt=urn:btih:fixture'}):
            src = GOOD + '\nSpider.playerContent=lambda *a: ' + repr(player)
            result = self.run_src(src, playback=True)
            self.assertEqual(result['category'], '接口未覆盖', result)
            self.assertFalse(result['coverage']['playback'])
        self.assertEqual(LocalHandler.records, [])

    def test_stream_empty_html_http_error_and_timeout(self):
        for path, category in [('/empty','接口异常'),('/html','接口异常'),
                               ('/status/403','媒体访问受限'),('/status/503','网络异常'),('/slow','超时')]:
            with self.subTest(path=path):
                src = GOOD + '\nSpider.playerContent=lambda *a: ' + repr({'parse':0,'url':self.origin+path})
                result = self.run_src(src, playback=True, timeout=.12 if path=='/slow' else 1,
                                      isolated=path=='/slow')
                self.assertEqual(result['category'], category, result)
                self.assertFalse(result['coverage']['playback'])

    def test_http_errors_classified_by_actual_status(self):
        for code, category in [(401,'需配置/登录'),(403,'需配置/登录'),
                               (404,'网络异常'),(429,'网络异常'),(500,'网络异常')]:
            with self.subTest(code=code):
                src = 'import urllib.request\n' + GOOD + '\nSpider.homeContent=lambda *a,**k: urllib.request.urlopen(%r)' % (self.origin+'/status/'+str(code))
                result = self.run_src(src, mode='quick')
                self.assertEqual(result['category'], category, result)
                self.assertIn(str(code), result['detail'])

    def test_no_unrelated_origin_probe(self):
        with patch.object(checker.urllib.request, 'urlopen', side_effect=AssertionError('extra network')):
            result = self.run_src('HOST="https://site.invalid"\n' + GOOD)
        self.assertEqual(result['status'], '通过', result)
        self.assertEqual(result['site'], 'https://site.invalid/')

    def test_java_entries_and_batch_compatibility(self):
        result = checker.inspect_source('demo.py', GOOD)
        self.assertEqual(result['status'], '通过', result)
        result = json.loads(checker.run_json(json.dumps([{'name':'demo.py','text':GOOD,'exercise':True},
                                                       {'name':'static.py','text':GOOD,'exercise':False}])) )
        self.assertEqual([row['status'] for row in result], ['通过','静态通过'])
        self.assertEqual(json.loads(checker.run_json('{}'))[0]['category'], '接口异常')


    def test_full_does_not_auto_search_real_titles(self):
        src = GOOD + """
Spider.homeVideoContent=lambda self: {"list":[{"vod_id":"video-real","vod_name":"Video"}]}
_original_search=Spider.searchContent
Spider.searchContent=lambda *a,**k: (_ for _ in ()).throw(AssertionError("automatic search"))
"""
        result = self.run_src(src, keyword='')
        self.assertEqual(result['status'], '通过', result)
        self.assertEqual(result['search_candidates'], [])
        self.assertFalse(result['coverage']['searchContent'])
        self.assertEqual(result['optional_checks']['searchContent']['status'], '未验证')
        self.assertTrue(result['coverage']['playerContent'])

    def test_no_real_samples_skips_optional_search_without_inventing_ids(self):
        src = GOOD + """
Spider.homeContent=lambda self,filter=False: {"class":[{"type_id":"real-cat","type_name":"分类"}],"list":[]}
Spider.categoryContent=lambda *a: {"list":[]}
Spider.searchContent=lambda *a: (_ for _ in ()).throw(AssertionError("search must be skipped"))
"""
        result = self.run_src(src, keyword='')
        self.assertEqual(result['category'], '接口未覆盖', result)
        self.assertFalse(result['coverage']['searchContent'])
        self.assertEqual(result['search_candidates'], [])
        self.assertEqual(result['optional_checks']['searchContent']['status'], '未验证')
        self.assertIn('未伪造 ID', self.stages(result, 'detailContent')[0]['detail'])
        self.assertEqual(result['sampling']['details_attempted'], 0)
        self.assertEqual(result['sampling']['players_attempted'], 0)
        self.assertNotIn('searchContent', result['uncovered_required'])

    def test_explicit_keyword_is_used_once_without_fallback(self):
        src = GOOD + """
search_calls=[]
def search_once(self,key,quick,pg="1"):
 search_calls.append(key)
 return {"list":[]}
Spider.searchContent=search_once
"""
        result = self.run_src(src, keyword=' manual ')
        self.assertEqual(result['status'], '通过', result)
        self.assertEqual(result['search_candidates'], [{
            'keyword':'manual','origin':'用户输入','field':'keyword',
            'attempted':True,'matched':False,'status':'空结果'}])
        self.assertFalse(result['coverage']['searchContent'])
        self.assertEqual(result['optional_checks']['searchContent']['status'], '警告')
        self.assertEqual(result['search_candidates'][0]['keyword'], 'manual')

    def test_explicit_search_miss_is_optional_and_not_retried(self):
        src = GOOD + '''
def search_for_manual(self,key,quick,pg="1"):
 if key!="爱": raise AssertionError("unexpected fallback search: "+key)
 return {"list":[]}
Spider.searchContent=search_for_manual
'''
        result = self.run_src(src, keyword='爱')
        self.assertEqual(result['status'], '通过', result)
        self.assertEqual(result['category'], '运行通过', result)
        self.assertEqual(len(result['search_candidates']), 1)
        self.assertEqual(result['search_candidates'][0]['keyword'], '爱')
        self.assertEqual(result['search_candidates'][0]['status'], '空结果')
        self.assertEqual(result['optional_checks']['searchContent']['status'], '警告')
        self.assertTrue(result['coverage']['playerContent'])

    def test_empty_optional_search_does_not_prevent_core_pass(self):
        result = self.run_src(GOOD+'\nSpider.searchContent=lambda *a,**k: (_ for _ in ()).throw(AssertionError("must skip"))', keyword='')
        self.assertEqual(result['category'], '运行通过', result)
        self.assertEqual(result['status'], '通过', result)
        self.assertFalse(result['coverage']['searchContent'])
        self.assertEqual(result['search_candidates'], [])
        self.assertNotIn('searchContent', result['uncovered_required'])
        self.assertEqual(result['optional_checks']['searchContent']['status'], '未验证')

    def test_search_bad_return_is_independent_interface_diagnostic(self):
        result = self.run_src(GOOD+'\nSpider.searchContent=lambda *a,**k: {"list":"bad"}', keyword='site-specific')
        self.assertEqual(result['category'], '运行通过', result)
        self.assertEqual(len(result['search_candidates']), 1)
        self.assertEqual(result['search_candidates'][0]['status'], '异常')
        self.assertFalse(result['coverage']['searchContent'])
        self.assertTrue(any(d['stage']=='searchContent' and d['category']=='接口异常' for d in result['diagnostics']))
        self.assertNotIn('另有接口异常', result['assessment'])
        self.assertNotIn('first_failure', result)

    def test_missing_search_method_does_not_reduce_core_status(self):
        result = self.run_src(GOOD + '\ndel Spider.searchContent', keyword='specific')
        self.assertEqual(result['status'], '通过', result)
        self.assertEqual(result['optional_checks']['searchContent']['status'], '未覆盖')
        self.assertFalse(result['coverage']['searchContent'])
        self.assertNotIn('searchContent', result['uncovered_required'])

    def test_explicit_search_hit_is_separately_proven(self):
        result = self.run_src(keyword='specific')
        self.assertEqual(result['status'], '通过', result)
        self.assertTrue(result['coverage']['searchContent'])
        self.assertEqual(result['optional_checks']['searchContent']['status'], '通过')
        self.assertEqual(result['search_candidates'][0]['status'], '命中')
        self.assertIn('searchContent', result['capabilities'])
        stages = [row['stage'] for row in result['checks']]
        self.assertLess(stages.index('playerContent'), stages.index('searchContent'))

    def test_search_exception_is_independent_of_proven_core(self):
        result = self.run_src(GOOD + '\nSpider.searchContent=lambda *a,**k: (_ for _ in ()).throw(RuntimeError("search fixture error"))')
        self.assertEqual(result['status'], '通过', result)
        self.assertEqual(result['optional_checks']['searchContent']['status'], '异常')
        self.assertTrue(result['coverage']['playerContent'])
        self.assertTrue(any(row['stage']=='searchContent' and 'search fixture error' in row['message'] for row in result['diagnostics']))
        self.assertNotIn('first_failure', result)

    def test_search_timeout_preserves_core_and_requests_worker_cleanup(self):
        src = 'import time\n' + GOOD + '\nSpider.searchContent=lambda *a,**k: time.sleep(1)'
        result = self.run_src(src, timeout=.05, isolated=True)
        self.assertEqual(result['status'], '通过', result)
        self.assertTrue(result['coverage']['playerContent'])
        self.assertEqual(result['optional_checks']['searchContent']['status'], '超时')
        self.assertTrue(result['worker_cleanup_required'])
        self.assertFalse(result['coverage']['searchContent'])
        self.assertNotIn('first_failure', result)

    def test_search_http_timeout_is_independent_and_cleanup_required(self):
        src = GOOD + '\nSpider.searchContent=lambda *a,**k: (_ for _ in ()).throw(TimeoutError("timed out"))'
        result = self.run_src(src, isolated=True)
        self.assertEqual(result['status'], '通过', result)
        self.assertEqual(result['optional_checks']['searchContent']['status'], '超时')
        self.assertTrue(result['worker_cleanup_required'])

    def test_search_error_does_not_mask_missing_required_category(self):
        src = GOOD + '\ndel Spider.categoryContent\nSpider.searchContent=lambda *a,**k: (_ for _ in ()).throw(RuntimeError("search fixture error"))'
        result = self.run_src(src)
        self.assertEqual(result['category'], '运行通过')
        self.assertNotIn('categoryContent', result['uncovered_required'])
        self.assertEqual(result['optional_checks']['categoryContent']['status'], '未覆盖')
        self.assertEqual(result['optional_checks']['searchContent']['status'], '异常')

    def test_base_spider_alias_is_minimal_and_explicit(self):
        src = 'from base.spider import BaseSpider\n'+GOOD.replace('class Spider:', 'class Spider(BaseSpider):')
        result = self.run_src(src)
        self.assertEqual(result['status'], '通过', result)
        self.assertIn('BaseSpider', self.stages(result,'base兼容')[0]['detail'])
        result = self.run_src('from base.spider import BaseSpider\nclass Spider(BaseSpider): pass')
        self.assertEqual(result['category'], '接口未覆盖')
        self.assertFalse(any(result['coverage'].values()))

    def test_legacy_short_renamed_and_keyword_only_signatures(self):
        src = GOOD + """
_original_category=Spider.categoryContent
_original_search=Spider.searchContent
_original_detail=Spider.detailContent
_original_player=Spider.playerContent
Spider.init=lambda self: None
Spider.homeContent=lambda self: {"class":[{"type_id":"cat-real","type_name":"Fixture"}],"list":[{"vod_id":"home-real","vod_name":"Home"}]}
Spider.categoryContent=lambda self,cid,page: _original_category(self,cid,page,True,{})
Spider.searchContent=lambda self,wd: _original_search(self,wd,False)
Spider.detailContent=lambda self,id: _original_detail(self,id)
Spider.playerContent=lambda self,flag,id: _original_player(self,flag,id,[])
"""
        result = self.run_src(src)
        self.assertEqual(result['status'], '通过', result)
        src = GOOD + '\n_original=Spider.searchContent\nSpider.searchContent=lambda self,*,search_key,quick=False,page_no="1": _original(self,search_key,quick,page_no)'
        self.assertEqual(self.run_src(src)['status'], '通过')

    def test_json_strings_bom_and_bytes_across_interfaces(self):
        for representation in ('json.dumps(value)', '"\\ufeff"+json.dumps(value)', 'json.dumps(value).encode("utf-8")'):
            src = GOOD + """
def wrap(fn):
 def inner(*a,**k):
  value=fn(*a,**k)
  if isinstance(value,str): value=json.loads(value)
  return REPRESENTATION
 return inner
for method in ('homeContent','categoryContent','searchContent','detailContent','playerContent'):
 setattr(Spider,method,wrap(getattr(Spider,method)))
""".replace('REPRESENTATION', representation)
            result = self.run_src(src)
            self.assertEqual(result['status'], '通过', result)
        with self.assertRaises(checker._SchemaError):
            checker._normal(b'\xff')

    def test_dependency_diagnostics_crypto_and_companion_modules(self):
        for message, module, distribution in [
            ("No module named 'Crypto'", 'Crypto', 'pycryptodome'),
            ('PyCryptodome 未安装', 'Crypto', 'pycryptodome'),
            ("No module named 'Cryptodome.Cipher'", 'Cryptodome.Cipher', 'pycryptodomex'),
            ("No module named 'sourcecheck_missing_companion'", 'sourcecheck_missing_companion', 'sourcecheck_missing_companion'),
            ("No module named 'requests'", 'requests', 'requests')]:
            with self.subTest(module=module):
                result = self.run_src('raise ImportError(%r)\n'%message+GOOD)
                self.assertEqual(result['category'], '缺依赖', result)
                diagnostic = result['diagnostics'][0]
                self.assertEqual(diagnostic['module'], module)
                self.assertEqual(diagnostic['distribution'], distribution)
                self.assertIn(module, result['detail'])
                self.assertTrue(result['next_action'])
                if module.startswith(('Crypto','Cryptodome')):
                    self.assertIn('需打包依赖', result['next_action'])
                    self.assertIn('Android ABI / CPython', result['next_action'])

    def test_diagnostics_next_action_all_results_bounded(self):
        for src, mode in [(GOOD,'full'), (GOOD,'quick'), (GOOD,'static'),
                          ('class Other: pass','full'), ('class Spider(:','full'),
                          (GOOD+'\nSpider.playerContent=lambda *a: {"parse":0,"url":""}','full')]:
            result = self.run_src(src, mode=mode)
            self.assertEqual(result['checker_version'], '2.6.7')
            self.assertIsInstance(result['diagnostics'], list)
            self.assertTrue(result['next_action'])
            self.assertLess(len(checker._encode(result).encode()), 96*1024)
        result = self.run_src(GOOD+'\nSpider.playerContent=lambda *a: {"parse":0,"url":""}')
        self.assertEqual(result['category'], '接口异常')
        self.assertEqual(result['diagnostics'][0]['stage'], 'playerContent')
        self.assertIn('player url 必须是非空字符串', result['next_action'])
        self.assertEqual(result['usability']['reason_code'], 'player_repeated_failure')
        stop = next(row for row in result['sampling']['stop_reasons']
                    if row['stage'] == 'playerContent')
        self.assertIn('cause', stop)
        self.assertEqual(stop['attempts'], 3)



    def test_missing_getname_is_optional_metadata_with_proven_content(self):
        result = self.run_src(GOOD + '\ndel Spider.getName', keyword='')
        self.assertEqual(result['status'], '通过', result)
        self.assertFalse(result['coverage']['getName'])
        self.assertTrue(result['coverage']['playerContent'])
        self.assertEqual(result['metadata_warnings'], ['getName'])
        self.assertNotIn('getName', result['uncovered_required'])
        self.assertIn('播放接口已通过', result['assessment'])
        self.assertIn('playerContent', result['capabilities'])

    def test_bad_getname_does_not_erase_content_success(self):
        result = self.run_src(GOOD + '\nSpider.getName=lambda self: None')
        self.assertEqual(result['status'], '通过', result)
        self.assertFalse(result['coverage']['getName'])
        self.assertEqual(self.stages(result,'getName')[0]['status'], '警告')
        self.assertTrue(result['diagnostics'])

    def test_init_remains_required_by_shell_call_contract(self):
        result = self.run_src(GOOD + '\ndel Spider.init')
        self.assertEqual(result['category'], '接口未覆盖', result)
        self.assertIn('init', result['uncovered_required'])
        self.assertTrue(result['coverage']['playerContent'])
        self.assertIn('未覆盖不等于源失效', result['assessment'])

    def test_partial_coverage_assessment_names_actual_success(self):
        src = GOOD + '\nSpider.categoryContent=lambda *a,**k: {"list":[]}'
        result = self.run_src(src)
        self.assertEqual(result['category'], '运行通过')
        self.assertNotIn('categoryContent', result['uncovered_required'])
        self.assertEqual(result['optional_checks']['categoryContent']['status'], '未验证')
        self.assertIn('播放接口已通过', result['assessment'])
        self.assertIn('playerContent', result['capabilities'])
        self.assertEqual(result['summary'], result['assessment'])
        self.assertEqual(result['sampling']['categories_attempted'], 0)
        self.assertFalse(result['coverage']['categoryContent'])

    def test_interface_failure_assessment_keeps_proven_capabilities(self):
        result = self.run_src(GOOD + '\nSpider.playerContent=lambda *a: {"parse":0,"url":""}')
        self.assertEqual(result['category'], '接口异常')
        self.assertIn('详情接口已通过', result['assessment'])
        self.assertIn('接口异常', result['assessment'])
        self.assertFalse(result['coverage']['playerContent'])
        self.assertNotIn('playerContent', result['capabilities'])



    def test_load_failure_summary_preserves_actual_exception(self):
        result = self.run_src('raise TypeError("constructor fixture")\n' + GOOD)
        self.assertEqual(result['category'], '代码异常', result)
        self.assertIn('模块加载', result['summary'])
        self.assertIn('constructor fixture', result['summary'])
        self.assertEqual(result['first_failure']['stage'], '模块加载')
        self.assertFalse(result['verification_scope']['dynamic_interfaces_executed'])
        self.assertFalse(result['verification_scope']['media_decoding_verified'])

    def test_interface_error_summary_identifies_failing_stage(self):
        result = self.run_src(GOOD + '\nSpider.playerContent=lambda *a: {"parse":0,"url":""}')
        self.assertIn('playerContent', result['summary'])
        self.assertEqual(result['first_failure']['stage'], 'playerContent')
        self.assertTrue(result['verification_scope']['dynamic_interfaces_executed'])
        self.assertFalse(result['verification_scope']['media_http_response_verified'])
        self.assertFalse(result['verification_scope']['media_decoding_verified'])

    def test_verification_scope_distinguishes_interfaces_stream_and_static(self):
        normal = self.run_src()
        self.assertTrue(normal['verification_scope']['dynamic_interfaces_executed'])
        self.assertFalse(normal['verification_scope']['media_http_response_verified'])
        self.assertNotIn('first_failure', normal)
        src = GOOD + '\nSpider.playerContent=lambda *a: ' + repr({'parse':0,'url':self.origin+'/large'})
        streamed = self.run_src(src, playback=True)
        self.assertTrue(streamed['verification_scope']['media_http_response_verified'])
        self.assertFalse(streamed['verification_scope']['media_decoding_verified'])
        static = self.run_src(mode='static')
        for key in ('dynamic_interfaces_executed', 'media_http_response_verified',
                    'media_decoding_verified', 'hls_segments_requested'):
            self.assertFalse(static['verification_scope'][key], static)
        self.assertEqual(static['verification_scope']['media_bytes_read'], 0)
        self.assertTrue(static['verification_scope']['sampled_not_exhaustive'])
        self.assertEqual(static['usability']['state'], '待验证')

    def test_detail_tries_later_real_samples_after_empty_details(self):
        src = GOOD + '''
Spider.homeContent=lambda self,filter=False: {"class":[{"type_id":"cat-real","type_name":"Fixture"}],"list":[{"vod_id":"one","vod_name":"One"},{"vod_id":"two","vod_name":"Two"}]}
Spider.homeVideoContent=lambda self: {"list":[]}
Spider.categoryContent=lambda *a: {"list":[{"vod_id":"category-real","vod_name":"Category"}]}
Spider.searchContent=lambda *a,**k: {"list":[{"vod_id":"search-real","vod_name":"Search"}]}
def detail(self,ids):
 if ids==["one"]: return {"list":[]}
 return {"list":[{"vod_id":ids[0],"vod_name":"Detail","vod_play_from":"line-a","vod_play_url":"Episode 1$opaque$token"}]}
Spider.detailContent=detail
'''
        result=self.run_src(src,keyword='')
        self.assertEqual(result['status'],'通过',result)
        self.assertTrue(result['coverage']['playerContent'],result)
        self.assertIn('detailContent',result['capabilities'])
        self.assertTrue(any(c['stage']=='详情候选' and c['status']=='空结果' for c in result['checks']))
        # Once a home-origin chain is proven, category sampling is optional and skipped.
        self.assertFalse(any(c['stage']=='样本串联' and '分类真实 vod_id' in c['detail']
                             for c in result['checks']), result)
        self.assertEqual(result['sampling']['origins_attempted'], ['首页'])
        self.assertEqual(result['sampling']['details_attempted'], 2)

    def test_detail_candidate_limit_bounds_serial_slow_source_calls(self):
        rows = [{'vod_id':'sample-%d'%i, 'vod_name':'Fixture title %d'%i} for i in range(8)]
        with tempfile.TemporaryDirectory() as folder:
            marker = Path(folder) / 'detail-calls.txt'
            src = GOOD + '''
Spider.homeContent=lambda self,filter=False: {"class":[{"type_id":"cat-real","type_name":"Fixture"}],"list":ROWS}
Spider.homeVideoContent=lambda self: {"list":[]}
Spider.categoryContent=lambda *a: {"list":[]}
Spider.searchContent=lambda *a,**k: {"list":[]}
def capped_detail(self,ids):
 with open(MARKER,"a") as stream: stream.write(ids[0]+"\\n")
 error=(LookupError,ValueError,RuntimeError)[int(ids[0].rsplit("-",1)[1])%3]
 raise error("fixture detail unavailable")
Spider.detailContent=capped_detail
'''.replace('ROWS', repr(rows)).replace('MARKER', repr(str(marker)))
            result = self.run_src(src, keyword='', directory=folder)
            attempted = marker.read_text().splitlines()
        self.assertEqual(len(attempted), checker.MAX_DETAIL_SAMPLES)
        self.assertEqual(result['category'], '代码异常', result)
        self.assertFalse(result['coverage']['detailContent'], result)
        cap_notes = [row for row in self.stages(result, '详情候选') if row['status']=='未覆盖']
        self.assertTrue(cap_notes, result)
        self.assertIn('另有 %d 个样本留待重测' % (len(rows) - 6), cap_notes[-1]['detail'])
        self.assertEqual(attempted, [row['vod_id'] for row in rows[:6]])
        self.assertIn('detailContent', result['sampling']['limits_reached'])
        self.assertEqual(result['usability']['state'], '待验证')

    def test_detail_candidate_error_is_recovered_by_later_real_sample(self):
        src = GOOD + '''
Spider.homeContent=lambda self,filter=False: {"class":[{"type_id":"cat-real","type_name":"Fixture"}],"list":[{"vod_id":"one","vod_name":"One"},{"vod_id":"two","vod_name":"Two"}]}
Spider.homeVideoContent=lambda self: {"list":[]}
Spider.categoryContent=lambda *a: {"list":[{"vod_id":"category-real","vod_name":"Category"}]}
Spider.searchContent=lambda *a,**k: {"list":[{"vod_id":"search-real","vod_name":"Search"}]}
def detail(self,ids):
 if ids==["one"]: raise LookupError("one sample is not indexed")
 return {"list":[{"vod_id":ids[0],"vod_name":"Detail","vod_play_from":"line-a","vod_play_url":"Episode 1$opaque$token"}]}
Spider.detailContent=detail
'''
        result=self.run_src(src,keyword='')
        self.assertEqual(result['status'],'通过',result)
        self.assertEqual(result['category'],'运行通过',result)
        self.assertTrue(result['coverage']['playerContent'],result)
        recovered=[row for row in result['diagnostics'] if row.get('stage')=='detailContent']
        self.assertTrue(recovered and all(row.get('recovered') for row in recovered),result)
        self.assertNotIn('first_failure',result)
        self.assertNotIn('失败阶段',result['assessment'])

    def test_search_miss_does_not_hide_playback_success(self):
        result=self.run_src(GOOD+'\nSpider.searchContent=lambda *a,**k: {"list":[]}',keyword='site-specific')
        self.assertEqual(result['category'],'运行通过',result)
        self.assertTrue(result['coverage']['playerContent'],result)
        self.assertIn('播放接口已通过',result['assessment'])
        self.assertEqual(result['availability'],'播放接口通过')
        self.assertNotIn('searchContent',result['uncovered_required'])

    def test_player_tries_later_real_video_after_first_player_error(self):
        src = GOOD + '''
Spider.homeContent=lambda self,filter=False: {"class":[{"type_id":"cat-real","type_name":"Fixture"}],"list":[{"vod_id":"one","vod_name":"One"},{"vod_id":"two","vod_name":"Two"}]}
Spider.homeVideoContent=lambda self: {"list":[]}
Spider.categoryContent=lambda *a: {"list":[{"vod_id":"category-real","vod_name":"Category"}]}
Spider.searchContent=lambda *a,**k: {"list":[{"vod_id":"search-real","vod_name":"Search"}]}
def detail(self,ids):
 return {"list":[{"vod_id":ids[0],"vod_name":"Detail","vod_play_from":"line-a","vod_play_url":"Episode 1$bad-play-id" if ids==["one"] else "Episode 1$good-play-id"}]}
Spider.detailContent=detail
def player(self,flag,id,vipFlags):
 if id=="bad-play-id": raise LookupError("first actual player sample unavailable")
 return {"parse":0,"jx":0,"url":"https://media.invalid/actual-fallback.m3u8","header":{}}
Spider.playerContent=player
'''
        result=self.run_src(src,keyword='')
        self.assertEqual(result['coverage']['playerContent'],True,result)
        self.assertEqual(result['status'],'通过',result)
        self.assertTrue(any(c['stage']=='样本串联' and '真实 vod_id' in c['detail'] for c in result['checks']))
        self.assertTrue(any(d.get('stage')=='playerContent' and d.get('recovered') for d in result['diagnostics']),result)
        self.assertFalse(any(c['stage']=='playerContent' and c['status']=='失效' for c in result['checks']),result)

    def test_one_real_video_cannot_consume_full_source_player_budget(self):
        rows = [{'vod_id':'id-%d'%i, 'vod_name':'Episode %d'%i,
                 'vod_play_from':'line', 'vod_play_url':'Episode$play-%d'%i}
                for i in range(20)]
        with tempfile.TemporaryDirectory() as folder:
            marker = Path(folder) / 'player-calls.txt'
            src = GOOD + '''
Spider.homeContent=lambda self,filter=False: {"class":[{"type_id":"cat-real","type_name":"Fixture"}],"list":[{"vod_id":"one","vod_name":"One"}]}
Spider.homeVideoContent=lambda self: {"list":[]}
Spider.categoryContent=lambda *a: {"list":[]}
Spider.searchContent=lambda *a,**k: {"list":[]}
Spider.detailContent=lambda self,ids: {"list":ROWS}
def capped_player(self,flag,id,vipFlags):
 with open(MARKER,"a") as stream: stream.write(id+"\\n")
 raise LookupError("fixture player unavailable "+id)
Spider.playerContent=capped_player
'''.replace('ROWS', repr(rows)).replace('MARKER', repr(str(marker)))
            with patch.object(checker, 'MAX_CONSECUTIVE_FAILURES', 99):
                result = self.run_src(src, keyword='', directory=folder)
            attempted = marker.read_text().splitlines()
        self.assertEqual(len(attempted), 4, result)
        self.assertEqual(result['sampling']['players_attempted'], 4)
        self.assertIn('单影片播放候选', result['sampling']['limits_reached'])
        self.assertNotIn('playerContent', result['sampling']['limits_reached'])
        self.assertEqual(result['usability']['state'], '待验证')

    def test_home_samples_are_bounded_and_candidate_fallback_is_real(self):
        rows=[{'vod_id':'v%d'%i,'vod_name':'Title %d'%i} for i in range(30)]
        clean=checker._rows({'list':rows})
        self.assertLessEqual(len(clean),checker.MAX_REAL_SAMPLES)
        self.assertEqual(clean[0]['vod_id'], 'v0')

    def test_260_sampling_contract_has_independent_limits(self):
        expected = {'MAX_CATEGORY_SAMPLES': 3, 'MAX_DETAIL_SAMPLES': 6,
                    'MAX_PLAYER_CANDIDATES': 12, 'MAX_PLAYER_PER_VIDEO': 4,
                    'MAX_LINES_PER_VIDEO': 3, 'MAX_EPISODES_PER_LINE': 2,
                    'MAX_MEDIA_CANDIDATES': 6, 'MAX_PROBE_READ': 16 * 1024,
                    'MAX_STREAM': 64 * 1024}
        self.assertEqual({name: getattr(checker, name) for name in expected}, expected)

    def test_run_file_defaults_to_media_probe_and_explicit_false_skips_it(self):
        src = GOOD + '\nSpider.playerContent=lambda *a: ' + repr(
            {'parse': 0, 'url': self.origin + '/stream.m3u8'})
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'default.py'
            path.write_text(src, encoding='utf-8')
            result = json.loads(checker.run_file(str(path), timeout=1))
            self.assertTrue(result['playback_requested'], result)
            self.assertTrue(result['coverage']['playback'], result)
            self.assertEqual(result['usability']['state'], '可用', result)
            self.assertEqual([p for p, _ in LocalHandler.records], ['/stream.m3u8'])
            self.assert_unverified_decode(result)
            LocalHandler.records.clear()
            result = json.loads(checker.run_file(str(path), timeout=1, playback=False))
        self.assertFalse(result['playback_requested'])
        self.assertFalse(result['coverage']['playback'])
        self.assertEqual(result['usability']['state'], '待验证', result)
        self.assertEqual(LocalHandler.records, [])
        self.assert_unverified_decode(result)

    def test_search_only_source_recovers_actual_media_chain(self):
        for home_override in ('', '\nSpider.homeContent=lambda *a,**k: {"class":[{}]}'):
            with self.subTest(home_override=bool(home_override)):
                src = scenario_source(
                    search=[video('search-only-real')],
                    details={'search-only-real': [playlist_video('search-only-real', 1, 1)]},
                    players={'search-only-real/l0/e0': {'parse': 0, 'url': self.origin + '/stream.m3u8'}})
                result, calls = self.run_traced(src + home_override, keyword='  专属关键词  ', playback=True)
                self.assertTrue(result['coverage']['searchContent'], result)
                self.assertTrue(result['coverage']['detailContent'], result)
                self.assertTrue(result['coverage']['playback'], result)
                self.assertEqual(result['usability']['state'], '部分可用', result)
                self.assertEqual([c for c in calls if c[0]=='search'], [['search', '专属关键词']])
                self.assertEqual([c for c in calls if c[0]=='detail'], [['detail', 'search-only-real']])
                self.assertEqual([c for c in calls if c[0]=='player'],
                                 [['player', 'line-0', 'search-only-real/l0/e0']])
                self.assertFalse(any(c[0]=='category' for c in calls), calls)
                self.assertEqual(result['media_evidence']['origin'], '搜索')
                self.assertEqual(result['sampling']['origins_attempted'], ['搜索'])
                self.assert_unverified_decode(result)

    def test_search_fallback_keeps_two_real_detail_slots(self):
        browse = [video('browse-%d' % i) for i in range(12)]
        search = [video('search-%d' % i) for i in range(3)]
        details = {row['vod_id']: [] for row in browse + search}
        details['search-1'] = [playlist_video('search-1', 1, 1)]
        src = scenario_source(home=browse, search=search, details=details,
                              players={'search-1/l0/e0': {'parse': 0, 'url': self.origin + '/large'}})
        result, calls = self.run_traced(src, keyword='specific', playback=True)
        expected = ['browse-%d' % i for i in range(3)] + ['search-0', 'search-1']
        self.assertEqual([c[1] for c in calls if c[0]=='detail'], expected)
        stop = next(row for row in result['sampling']['stop_reasons']
                    if row['stage'] == 'detailContent')
        self.assertEqual((stop['attempts'], stop['origin']), (3, '首页'))
        self.assertEqual(result['sampling']['details_attempted'], 5)
        self.assertEqual(result['media_evidence']['origin'], '搜索')
        self.assertTrue(result['coverage']['playback'], result)
        self.assert_unverified_decode(result)

    def test_search_fallback_reserves_player_and_media_byte_budget(self):
        browse = [video('browse-%d' % i) for i in range(8)]
        details = {row['vod_id']: [playlist_video(row['vod_id'])] for row in browse}
        players = {}
        for row in browse:
            for line in range(3):
                for episode in range(2):
                    play_id = '%s/l%d/e%d' % (row['vod_id'], line, episode)
                    path = '/browse-invalid/' + play_id
                    LocalHandler.responses[path] = (200, 'application/octet-stream', b'X' * (32 * 1024))
                    players[play_id] = {'parse': 0, 'url': self.origin + path}
        details['search-real'] = [playlist_video('search-real', 1, 1)]
        players['search-real/l0/e0'] = {'parse': 0, 'url': self.origin + '/large'}
        src = scenario_source(home=browse, search=[video('search-real')], details=details, players=players)
        result, calls = self.run_traced(src, keyword='specific', playback=True)
        self.assertTrue(result['coverage']['playback'], result)
        self.assertEqual(result['media_evidence']['origin'], '搜索')
        self.assertEqual(result['sampling']['media_attempted'], 4)
        self.assertEqual(result['sampling']['media_bytes'], 64 * 1024, result)
        self.assertLessEqual(result['sampling']['players_attempted'], 12)
        self.assertLessEqual(result['sampling']['media_attempted'], 6)
        self.assertTrue(any(row['stage'] == 'playback' and row['attempts'] == 3
                            and row['origin'] == '首页' for row in result['sampling']['stop_reasons']), result)
        self.assertEqual([c for c in calls if c[0]=='search'], [['search', 'specific']])
        self.assertIn(['player', 'line-0', 'search-real/l0/e0'], calls)
        self.assertEqual([p for p, _ in LocalHandler.records][-1], '/large')
        self.assert_unverified_decode(result)

    def test_search_fallback_reserves_four_player_calls_after_browse_errors(self):
        browse = [video('b%d' % i) for i in range(6)]
        details = {row['vod_id']: [playlist_video(row['vod_id'])] for row in browse}
        players = {'b%d/l%d/e%d' % (v, line, episode): 'browse player failed'
                   for v in range(6) for line in range(3) for episode in range(2)}
        details['search-real'] = [playlist_video('search-real')]
        for line, episode in ((0, 0), (1, 0), (2, 0)):
            players['search-real/l%d/e%d' % (line, episode)] = 'search candidate %d unavailable' % line
        players['search-real/l0/e1'] = {'parse': 0, 'url': self.origin + '/large'}
        result, calls = self.run_traced(
            scenario_source(home=browse, search=[video('search-real')], details=details, players=players),
            keyword='specific', playback=True)
        attempted = [c[2] for c in calls if c[0]=='player']
        self.assertEqual(len([play_id for play_id in attempted if play_id.startswith('b')]), 3)
        self.assertEqual(attempted[-4:], ['search-real/l0/e0', 'search-real/l1/e0',
                                        'search-real/l2/e0', 'search-real/l0/e1'])
        self.assertEqual(result['sampling']['players_attempted'], 7)
        self.assertEqual(result['sampling']['media_attempted'], 1)
        self.assertTrue(any(row['stage'] == 'playerContent' and row['origin'] == '首页'
                            and row['attempts'] == 3 for row in result['sampling']['stop_reasons']), result)
        self.assertEqual(result['media_evidence']['origin'], '搜索')
        self.assertTrue(result['coverage']['playback'], result)
        self.assert_unverified_decode(result)

    def test_search_fallback_probes_search_media_after_browse_early_stop(self):
        browse = [video('b%d' % i) for i in range(6)]
        details = {row['vod_id']: [playlist_video(row['vod_id'], 1, 1)] for row in browse}
        players = {}
        for v in range(6):
            play_id = 'b%d/l0/e0' % v
            path = '/reserve-small/' + play_id
            LocalHandler.responses[path] = (200, 'application/octet-stream', b'invalid')
            players[play_id] = {'parse': 0, 'url': self.origin + path}
        details['search-real'] = [playlist_video('search-real', 1, 1)]
        players['search-real/l0/e0'] = {'parse': 0, 'url': self.origin + '/stream.m3u8'}
        result, _ = self.run_traced(
            scenario_source(home=browse, search=[video('search-real')], details=details, players=players),
            keyword='specific', playback=True)
        self.assertEqual(result['sampling']['media_attempted'], 4)
        self.assertEqual(len(LocalHandler.records), 4)
        self.assertEqual(LocalHandler.records[-1][0], '/stream.m3u8')
        stream_body = b'#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:2,\nsegment.ts\n'
        self.assertEqual(result['sampling']['media_bytes'], 3 * len(b'invalid') + len(stream_body))
        self.assertTrue(any(row['stage'] == 'playback' and row['origin'] == '首页'
                            and row['attempts'] == 3 for row in result['sampling']['stop_reasons']), result)
        self.assertEqual(result['media_evidence']['origin'], '搜索')
        self.assertTrue(result['coverage']['playback'], result)
        self.assert_unverified_decode(result)

    def test_multiple_categories_videos_lines_and_episodes_recover_media(self):
        categories = [{'type_id': 'cat-%d' % i, 'type_name': 'Category %d' % i} for i in range(5)]
        home = [video('home-%d' % i) for i in range(12)]
        category_rows = {'cat-0': [], 'cat-1': [],
                         'cat-2': [video('no-playlist'), video('working')]}
        details = {row['vod_id']: [] for row in home}
        details.update({'no-playlist': [video('no-playlist')], 'working': [playlist_video('working', 4, 3)]})
        players = {'working/l0/e0': {'parse': 1, 'url': self.origin + '/html'},
                   'working/l1/e0': {'parse': 0, 'url': 'magnet:?xt=urn:btih:fixture'},
                   'working/l2/e0': {'parse': 0, 'url': self.origin + '/html'},
                   'working/l0/e1': {'parse': 0, 'url': self.origin + '/stream.m3u8'}}
        src = scenario_source(home=home, categories=categories, category_rows=category_rows,
                              details=details, players=players)
        src += '''
_original_category=Spider.categoryContent
def category(self,tid,pg,filter,extend):
 if tid=="cat-0":
  record("category",tid)
  raise LookupError("first real category unavailable")
 return _original_category(self,tid,pg,filter,extend)
Spider.categoryContent=category
'''
        result, calls = self.run_traced(src, keyword='', playback=True)
        self.assertEqual([c[1] for c in calls if c[0]=='category'], ['cat-0', 'cat-1', 'cat-2'])
        self.assertEqual([c[1] for c in calls if c[0]=='detail'],
                         ['home-0', 'home-1', 'no-playlist', 'working'])
        self.assertEqual([c[2] for c in calls if c[0]=='player'],
                         ['working/l0/e0', 'working/l1/e0', 'working/l2/e0', 'working/l0/e1'])
        self.assertEqual([p for p, _ in LocalHandler.records], ['/html', '/stream.m3u8'])
        self.assertEqual(result['sampling']['categories_attempted'], 3)
        self.assertEqual(result['sampling']['players_attempted'], 4)
        self.assertEqual(result['media_evidence']['origin'], '分类3')
        self.assertEqual(result['media_evidence']['line'], 'line-0')
        self.assertTrue(result['parser_required_seen'])
        self.assertTrue(result['non_http_seen'])
        self.assertTrue(result['coverage']['categoryContent'])
        self.assertTrue(result['coverage']['playback'], result)
        self.assertEqual(result['usability']['state'], '部分可用', result)
        self.assertTrue(all(d.get('recovered') for d in result['diagnostics']
                            if d['stage'] in ('categoryContent', 'playback')), result)
        self.assert_unverified_decode(result)

    def test_play_samples_round_robins_three_lines_two_episodes(self):
        row = playlist_video('real', lines=5, episodes=4)
        samples = checker._play_samples(row)
        self.assertEqual(samples, [('line-0', 'real/l0/e0'), ('line-1', 'real/l1/e0'),
                                   ('line-2', 'real/l2/e0'), ('line-0', 'real/l0/e1'),
                                   ('line-1', 'real/l1/e1'), ('line-2', 'real/l2/e1')])
        self.assertEqual(checker._play_samples(video('no-playlist')), [])
        opaque = dict(video('opaque'), vod_play_from='line', vod_play_url='Episode$real$opaque$token')
        self.assertEqual(checker._play_samples(opaque), [('line', 'real$opaque$token')])

    def test_fair_samples_deduplicate_ids_and_give_each_origin_a_turn(self):
        pools = [('首页', [video('h%d' % i) for i in range(12)]),
                 ('首页推荐', [video('r%d' % i) for i in range(12)]),
                 ('分类', [video('c%d' % i) for i in range(12)]),
                 ('搜索', [video('h0'), video('s1'), video('s2')])]
        selected = checker._fair_samples(pools)
        self.assertEqual(selected[:6], [('h0', '首页'), ('r0', '首页推荐'), ('c0', '分类'),
                                        ('h1', '首页'), ('r1', '首页推荐'), ('c1', '分类')])
        self.assertIn(('s1', '搜索'), selected)
        self.assertEqual(len(selected), 12)
        self.assertEqual(len({str(key) for key, _ in selected}), 12)
        self.assertTrue(all(any(key==row['vod_id'] for _, rows in pools for row in rows)
                            for key, _ in selected))

    def test_fair_detail_budget_spans_home_recommendations_and_all_categories(self):
        pools = [[video('%s-%d' % (origin, i)) for i in range(12)] for origin in ('h', 'r', 'c0', 'c1', 'c2')]
        categories = [{'type_id': 'cat-%d' % i, 'type_name': 'Category %d' % i} for i in range(3)]
        details = {row['vod_id']: [] for rows in pools for row in rows}
        src = scenario_source(home=pools[0], home_video=pools[1], categories=categories,
                              category_rows={'cat-%d' % i: pools[i+2] for i in range(3)}, details=details)
        result, calls = self.run_traced(src, keyword='', playback=True)
        self.assertEqual([c[1] for c in calls if c[0]=='detail'],
                         ['h-0', 'r-0', 'c0-0', 'c1-0', 'c2-0', 'h-1'])
        self.assertEqual(result['sampling']['details_attempted'], 6)
        self.assertEqual(result['sampling']['origins_attempted'], ['首页', '首页推荐', '分类', '分类2', '分类3'])
        self.assertEqual(result['sampling']['players_attempted'], 0)
        self.assertEqual(result['usability']['state'], '待验证', result)
        self.assertIn('detailContent', result['sampling']['limits_reached'])
        self.assertFalse(any(c[0]=='search' for c in calls), calls)

    def test_player_content_attempts_have_distinct_video_and_source_caps(self):
        videos = [video('v%d' % i) for i in range(6)]
        details = {row['vod_id']: [playlist_video(row['vod_id'])] for row in videos}
        players = {'v%d/l%d/e%d' % (v, line, episode): 'actual candidate unavailable '+chr(65+v)+chr(65+line)+chr(65+episode)
                   for v in range(6) for line in range(3) for episode in range(2)}
        result, calls = self.run_traced(scenario_source(home=videos, details=details, players=players), keyword='')
        attempted = [c[2] for c in calls if c[0]=='player']
        expected = ['v%d/l%d/e%d' % (v, line, episode)
                    for v in range(3) for line, episode in ((0, 0), (1, 0), (2, 0), (0, 1))]
        self.assertEqual(attempted, expected)
        self.assertEqual(result['sampling']['players_attempted'], 12)
        self.assertIn('单影片播放候选', result['sampling']['limits_reached'])
        self.assertIn('playerContent', result['sampling']['limits_reached'])
        self.assertTrue(any('停止继续调用' in c['detail'] for c in self.stages(result, 'player候选')), result)
        self.assertEqual(result['usability']['state'], '待验证', result)
        self.assertEqual(LocalHandler.records, [])

    def test_duplicate_real_media_urls_are_probed_only_once(self):
        videos = [video('v%d' % i) for i in range(4)]
        details = {row['vod_id']: [playlist_video(row['vod_id'])] for row in videos}
        players = {'v%d/l%d/e%d' % (v, line, episode): {'parse': 0, 'url': self.origin + '/html'}
                   for v in range(4) for line in range(3) for episode in range(2)}
        result, calls = self.run_traced(scenario_source(home=videos, details=details, players=players),
                                        keyword='', playback=True)
        self.assertGreater(len([c for c in calls if c[0]=='player']), 1)
        self.assertEqual([p for p, _ in LocalHandler.records], ['/html'])
        self.assertEqual(result['sampling']['media_attempted'], 1)
        self.assertEqual(result['sampling']['media_bytes'], len(b'<html>login</html>'))
        self.assertFalse(result['coverage']['playback'])
        self.assert_unverified_decode(result)

    def test_failed_media_reads_share_source_wide_64k_budget(self):
        videos = [video('v%d' % i) for i in range(6)]
        details = {row['vod_id']: [playlist_video(row['vod_id'])] for row in videos}
        players = {}
        for v in range(6):
            for line in range(3):
                for episode in range(2):
                    play_id = 'v%d/l%d/e%d' % (v, line, episode)
                    path = '/oversize-invalid/' + play_id
                    LocalHandler.responses[path] = (200, 'application/octet-stream', b'X' * (64 * 1024))
                    players[play_id] = {'parse': 0, 'url': self.origin + path}
        details['search-real'] = [playlist_video('search-real', 1, 1)]
        players['search-real/l0/e0'] = {'parse': 0,
                                        'url': self.origin + '/oversize-invalid/search-real'}
        LocalHandler.responses['/oversize-invalid/search-real'] = (
            200, 'application/octet-stream', b'X' * (64 * 1024))
        result, calls = self.run_traced(
            scenario_source(home=videos, search=[video('search-real')], details=details, players=players),
            keyword='specific', playback=True)
        self.assertFalse(result['coverage']['playback'], result)
        self.assertTrue(any(row['stage'] == 'playback' and row['origin'] == '首页'
                            and row['attempts'] == 3 for row in result['sampling']['stop_reasons']), result)
        self.assertIn(['player', 'line-0', 'search-real/l0/e0'], calls)
        self.assertEqual(result['sampling']['media_attempted'], 4)
        self.assertEqual(result['sampling']['media_bytes'], 64 * 1024)
        self.assertEqual(result['verification_scope']['media_bytes_read'], 64 * 1024)
        self.assertEqual(len(LocalHandler.records), 4)
        self.assertTrue(all(headers['Range']=='bytes=0-16383' for _, headers in LocalHandler.records))
        self.assertIn('媒体响应', result['sampling']['limits_reached'])
        self.assertEqual(result['usability']['state'], '待验证', result)
        self.assertEqual(result['usability']['reason_code'], 'sample_budget_exhausted')
        self.assertIn('已测详情', result['usability']['reason'])
        self.assert_unverified_decode(result)

    def test_media_attempt_cap_applies_before_byte_budget_is_exhausted(self):
        videos = [video('v%d' % i) for i in range(4)]
        details = {row['vod_id']: [playlist_video(row['vod_id'])] for row in videos}
        players = {}
        for v in range(4):
            for line in range(3):
                for episode in range(2):
                    play_id = 'v%d/l%d/e%d' % (v, line, episode)
                    path = '/small-invalid/' + play_id
                    LocalHandler.responses[path] = (200, 'application/octet-stream', b'not media')
                    players[play_id] = {'parse': 0, 'url': self.origin + path}
        with patch.object(checker, 'MAX_CONSECUTIVE_FAILURES', 99):
            result, _ = self.run_traced(scenario_source(home=videos, details=details, players=players),
                                        keyword='', playback=True)
        self.assertEqual(result['sampling']['media_attempted'], 6)
        self.assertEqual(result['sampling']['media_bytes'], 6 * len(b'not media'))
        self.assertEqual(len(LocalHandler.records), 6)
        self.assertEqual(len({path for path, _ in LocalHandler.records}), 6)
        self.assertIn('媒体响应', result['sampling']['limits_reached'])
        self.assertFalse(result['coverage']['playback'])
        self.assert_unverified_decode(result)

    def test_generic_binary_mime_requires_media_signature(self):
        evidence, budget = self.probe_response('/binary-mp4', MP4_HEADER + b'\x00' * 32)
        self.assertIn('HTTP 200', evidence)
        self.assertIn('未验证解码', evidence)
        self.assertEqual(budget['media_bytes'], len(MP4_HEADER) + 32)
        for index, body in enumerate((b'X' * 1024, b'G' + b'X' * 1024,
                                      b'RIFF' + b'\x00' * 4 + b'WEBP' + b'X' * 128)):
            with self.subTest(index=index), self.assertRaises(checker._SchemaError):
                self.probe_response('/binary-invalid-%d' % index, body)

    def test_recognizable_container_signatures_accept_bounded_http_evidence(self):
        signatures = {'mp4': MP4_HEADER,
                      'flv': b'FLV\x01\x05\x00\x00\x00\x09',
                      'ogg': b'OggS\x00' + bytes(22),
                      'id3': b'ID3\x03' + bytes(6),
                      'wav': b'RIFF' + bytes(4) + b'WAVE',
                      'avi': b'RIFF' + bytes(4) + b'AVI ',
                      'ts': (b'\x47' + bytes(187)) * 3,
                      'm2ts': (bytes(4) + b'\x47' + bytes(187)) * 3,
                      'webm': b'\x1a\x45\xdf\xa3', 'flac': b'fLaC'}
        for name, body in signatures.items():
            with self.subTest(container=name):
                evidence, budget = self.probe_response('/signature/' + name, body)
                self.assertIn('未验证解码', evidence)
                self.assertEqual(budget['media_bytes'], len(body))

    def test_truncated_and_lookalike_container_signatures_do_not_verify(self):
        false_signatures = [b'\x00\x00\x00\x18ftyp', b'FLV\x02' + bytes(20), b'FLV\x01',
                            b'OggS\x01' + bytes(30), b'OggS\x00', b'ID3\x05' + bytes(20),
                            b'ID3\x03', b'RIFF' + bytes(4) + b'WEBP',
                            b'RIFF' + bytes(4) + b'WAVE'[:3],
                            b'\x47' + bytes(600), bytes(4) + b'\x47' + bytes(600)]
        for index, body in enumerate(false_signatures):
            with self.subTest(index=index), self.assertRaises(checker._SchemaError):
                self.probe_response('/lookalike/%d' % index, body)

    def test_hls_media_and_master_manifests_need_no_child_requests(self):
        manifests = [b'#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:2,\nsegment.ts\n',
                     b'#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=640000\nvariant/index.m3u8\n',
                     b'\xef\xbb\xbf#EXTM3U\r\n#EXTINF:2,\r\n../segments/a.ts?token=fixture\r\n']
        for index, body in enumerate(manifests):
            with self.subTest(index=index):
                evidence, budget = self.probe_response('/hls/%d.m3u8' % index, body,
                                                       'application/vnd.apple.mpegurl')
                self.assertIn('HLS 清单', evidence)
                self.assertEqual(budget['media_bytes'], len(body))
        self.assertEqual([p for p, _ in LocalHandler.records], ['/hls/%d.m3u8' % i for i in range(3)])

    def test_hls_missing_tags_uris_and_forged_responses_do_not_verify(self):
        invalid = [b'#EXTM3U\n', b'#EXTM3U\n#EXT-X-TARGETDURATION:2\n',
                   b'#EXTM3U\n#EXTINF:2,\n', b'#EXTM3U\nsegment.ts\n',
                   b'#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\n',
                   b'#EXTM3U\n#EXTINF:2,\nfile:///tmp/fixture.ts\n',
                   b'#EXTM3U\n#EXTINF:2,\njavascript:fixture\n',
                   b'#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=0\nvariant.m3u8\n',
                   b'#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=bad\nvariant.m3u8\n',
                   b'#EXTM3U\n#EXTINF:2,\nhttp://127.0.0.1:bad/segment.ts\n',
                   b'#EXTM3U\n#EXTINF:2,\nsegment name.ts\n',
                   b'<html>login</html>', b'{"error":"login"}', b'X' * 128]
        for index, body in enumerate(invalid):
            with self.subTest(index=index), self.assertRaises(checker._SchemaError):
                self.probe_response('/forged/%d.m3u8' % index, body, 'application/vnd.apple.mpegurl')

    def test_hls_invalid_duration_and_html_uri_are_not_media(self):
        for index, body in enumerate((b'#EXTM3U\n#EXTINF:not-a-duration,\nsegment.ts\n',
                                      b'#EXTM3U\n#EXTINF:2,\n<html>login</html>\n')):
            with self.subTest(index=index), self.assertRaises(checker._SchemaError):
                self.probe_response('/malformed-hls/%d.m3u8' % index, body, 'application/vnd.apple.mpegurl')

    def test_html_and_json_bodies_do_not_pass_even_with_media_mime(self):
        for index, body in enumerate((b'<html>login</html>', b'<!DOCTYPE html>login', b'{"error":1}', b'[1,2]')):
            for mime in ('video/mp4', 'application/octet-stream'):
                with self.subTest(index=index, mime=mime), self.assertRaises(checker._SchemaError):
                    self.probe_response('/fake-media/%d' % index, body, mime)

    def test_range_override_is_case_insensitive_and_206_is_valid(self):
        LocalHandler.responses['/partial'] = (206, 'video/mp4', MP4_HEADER)
        budget = {'media_bytes': 0}
        evidence = checker._stream_probe({'url': self.origin + '/partial',
                                         'header': {'range': 'bytes=0-', 'Range': 'bytes=0-99999999',
                                                    'X-Fixture': 'preserved'}}, 1, 16 * 1024, budget)
        self.assertIn('HTTP 206', evidence)
        headers = LocalHandler.records[-1][1]
        ranges = [value for name, value in headers.items() if name.lower()=='range']
        self.assertEqual(ranges, ['bytes=0-16383'])
        self.assertEqual(headers['X-Fixture'], 'preserved')
        self.assertEqual(budget['media_bytes'], len(MP4_HEADER))

    def test_usability_six_states_preserve_evidence_and_unverified_decoding(self):
        media_src = GOOD + '\nSpider.playerContent=lambda *a: ' + repr(
            {'parse': 0, 'url': self.origin + '/stream.m3u8'})
        cases = [('可用', media_src, True),
                 ('部分可用', media_src + '\ndel Spider.categoryContent', True),
                 ('待验证', GOOD, False),
                 ('环境异常', 'import sourcecheck_missing_dep_xyz\n' + GOOD, False),
                 ('需配置', GOOD + '\nSpider.init=lambda *a: (_ for _ in ()).throw(ValueError("missing token config"))', False),
                 ('疑似失效', 'class Spider(:\n pass\n', False)]
        states = set()
        for state, src, playback in cases:
            with self.subTest(state=state):
                result = self.run_src(src, keyword='', playback=playback)
                self.assertEqual(result['usability']['state'], state, result)
                self.assertTrue(result['usability']['reason'])
                self.assert_unverified_decode(result)
                states.add(result['usability']['state'])
        self.assertEqual(states, {'可用', '部分可用', '待验证', '环境异常', '需配置', '疑似失效'})

    def test_optional_search_failure_and_metadata_do_not_erase_usable_media(self):
        src = GOOD + '\nSpider.playerContent=lambda *a: ' + repr(
            {'parse': 0, 'url': self.origin + '/large'}) + '''
Spider.searchContent=lambda *a,**k: (_ for _ in ()).throw(RuntimeError("optional search error"))
Spider.getName=lambda *a: None
'''
        result = self.run_src(src, keyword='specific', playback=True)
        self.assertTrue(result['coverage']['playback'], result)
        self.assertEqual(result['usability']['state'], '可用', result)
        self.assertEqual(result['optional_checks']['searchContent']['status'], '异常')
        self.assertIn('getName', result['metadata_warnings'])
        self.assert_unverified_decode(result)

    def test_quick_failures_keep_actual_usability_state(self):
        cases = [('环境异常', 'import sourcecheck_missing_dep_xyz\n' + GOOD),
                 ('需配置', GOOD + '\nSpider.init=lambda *a: (_ for _ in ()).throw(ValueError("missing token"))'),
                 ('疑似失效', 'class Spider(:\n pass\n'),
                 ('环境异常', GOOD + '\nSpider.homeContent=lambda *a,**k: (_ for _ in ()).throw(OSError("network unreachable"))')]
        for state, src in cases:
            with self.subTest(state=state, source=src[:40]):
                result = self.run_src(src, mode='quick', keyword='')
                self.assertEqual(result['usability']['state'], state, result)
                self.assertFalse(result['coverage']['playback'])
                self.assert_unverified_decode(result)
        normal = self.run_src(mode='quick', keyword='')
        self.assertEqual(normal['usability']['state'], '待验证', normal)

    def test_detector_exception_is_environment_failure_with_cleanup(self):
        with patch.object(checker, '_run_file_impl', side_effect=RuntimeError('detector fixture')):
            result = json.loads(checker.run_file('/unused/local/fixture.py'))
        self.assertEqual(result['category'], '检测器异常', result)
        self.assertEqual(result['usability']['state'], '环境异常', result)
        self.assertTrue(result['worker_cleanup_required'])
        self.assertIn('detector fixture', result['detail'])
        self.assertFalse(result['verification_scope']['media_http_response_verified'])
        self.assert_unverified_decode(result)

    def test_usability_http_failures_distinguish_gone_config_and_environment(self):
        for code, state, reason_code in ((404, '疑似失效', 'media_address_gone'),
                                         (410, '疑似失效', 'media_address_gone'),
                                         (403, '环境异常', 'access_restricted'),
                                         (503, '环境异常', 'network_error')):
            with self.subTest(code=code):
                videos = [video('v0'), video('v1')]
                details = {row['vod_id']: [playlist_video(row['vod_id'], 1, 1)] for row in videos}
                players = {'v%d/l0/e0' % i: {'parse': 0, 'url': self.origin + '/status/%d' % code}
                           for i in range(2)}
                result, _ = self.run_traced(scenario_source(home=videos, details=details, players=players),
                                            keyword='', playback=True)
                self.assertEqual(result['usability']['state'], state, result)
                self.assertEqual(result['usability']['reason_code'], reason_code, result)
                self.assertFalse(result['coverage']['playback'])
                self.assertEqual(result['sampling']['players_attempted'], 2)
                self.assertFalse(result['sampling']['limits_reached'])
                self.assertTrue(any(str(code) in row['message'] for row in result['diagnostics']), result)
                self.assert_unverified_decode(result)

    def test_parser_and_non_http_instructions_remain_pending_without_probe(self):
        players = [{'parse': 1, 'url': self.origin + '/large'},
                   {'parse': 0, 'jx': 1, 'url': self.origin + '/large'},
                   {'parse': 0, 'url': 'magnet:?xt=urn:btih:fixture'}]
        for player in players:
            with self.subTest(player=player):
                result = self.run_src(GOOD + '\nSpider.playerContent=lambda *a: ' + repr(player), playback=True)
                self.assertEqual(result['usability']['state'], '待验证', result)
                self.assertTrue(result['coverage']['playerContent'])
                self.assertFalse(result['coverage']['playback'])
                self.assertEqual(result['sampling']['media_attempted'], 0)
                self.assert_unverified_decode(result)
        self.assertEqual(LocalHandler.records, [])

    def selftest_modules(self, wrong=False):
        import types
        key = bytes.fromhex('000102030405060708090a0b0c0d0e0f')
        plaintext = bytes.fromhex('00112233445566778899aabbccddeeff')
        ciphertext = bytes.fromhex('69c4e0d86a7b0430d8cdb78070b4c55a')
        case = self
        class Cipher:
            def encrypt(self, value):
                case.assertEqual(value, plaintext)
                return bytes(16) if wrong else ciphertext
            def decrypt(self, value):
                case.assertEqual(value, ciphertext)
                return plaintext
        def new(actual_key, mode):
            case.assertEqual(actual_key, key)
            case.assertEqual(mode, 1)
            return Cipher()
        return {'requests': types.SimpleNamespace(Session=lambda: None, get=lambda: None, __version__='fixture'),
                'Crypto.Cipher.AES': types.SimpleNamespace(new=new, MODE_ECB=1)}

    def test_runtime_selftest_known_vector_and_requests(self):
        modules = self.selftest_modules()
        with patch.object(checker.importlib, 'import_module', side_effect=lambda name: modules[name]) as load:
            result = json.loads(checker.runtime_selftest())
        self.assertTrue(result['ok'], result)
        self.assertEqual([x.args[0] for x in load.call_args_list], ['requests','Crypto.Cipher.AES'])
        self.assertEqual(result['checks'][-1]['ciphertext'], '69c4e0d86a7b0430d8cdb78070b4c55a')
        self.assertEqual(result['category'], '运行环境')
        self.assertFalse(result['worker_cleanup_required'])

    def test_runtime_selftest_missing_dependency_and_native_failure(self):
        modules = self.selftest_modules()
        for exc in (ModuleNotFoundError("No module named 'Crypto'", name='Crypto'),
                    OSError('dlopen failed: missing _raw_aes.so'),
                    RuntimeError('native loader fixture')):
            def load(name):
                if name == 'requests':
                    return modules[name]
                raise exc
            with patch.object(checker.importlib, 'import_module', side_effect=load):
                result = json.loads(checker.runtime_selftest())
            self.assertFalse(result['ok'], result)
            self.assertEqual(result['category'], '运行环境')
            self.assertEqual(result['diagnostics'][0]['category'], '运行环境')
            self.assertIn('暂停整批', result['next_action'])
            self.assertIn('Crypto.Cipher.AES', result['detail'])

    def test_runtime_selftest_wrong_vector_and_shadowed_requests(self):
        modules = self.selftest_modules(wrong=True)
        with patch.object(checker.importlib, 'import_module', side_effect=lambda name: modules[name]):
            result = json.loads(checker.runtime_selftest())
        self.assertFalse(result['ok'], result)
        self.assertIn('已知向量', result['detail'])
        with patch.object(checker.importlib, 'import_module', return_value=object()) as load:
            result = json.loads(checker.runtime_selftest())
        self.assertFalse(result['ok'])
        self.assertIn('requests', result['detail'])
        self.assertEqual(load.call_count, 1)

    def test_runtime_selftest_timeout_requires_worker_cleanup(self):
        with patch.object(checker, '_timed', side_effect=checker._StepTimeout('fixture timeout')):
            result = json.loads(checker.runtime_selftest())
        self.assertFalse(result['ok'])
        self.assertTrue(result['worker_cleanup_required'])
        self.assertEqual(result['cause_category'], '超时')



if __name__ == '__main__':
    unittest.main()
