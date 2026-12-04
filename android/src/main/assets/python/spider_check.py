# -*- coding: utf-8 -*-
"""Bounded Spider checks inside the disposable Chaquopy service process.

A timed-out daemon is deliberately left for the Java worker's process cleanup.
This is a compatibility checker, not an in-process sandbox or a media decoder.
"""
import ast
import importlib
import importlib.util
import inspect
import http.client
import io
import json
import os
import re
import socket
import sys
import threading
import time
import types
import urllib.error
import urllib.parse
import urllib.request

CONTENT_CORE = ('homeContent', 'categoryContent', 'searchContent', 'detailContent', 'playerContent')
FULL_REQUIRED = ('init', 'homeContent', 'detailContent', 'playerContent')
CORE = ('init', 'getName') + CONTENT_CORE
MAX_SOURCE = 8 * 1024 * 1024
MAX_RETURN = 512 * 1024
MAX_ROWS = 1000
MAX_TEXT = 128 * 1024
MAX_LOG = 4096
MAX_STREAM = 64 * 1024
CHECKER_VERSION = '2.6.7'
MAX_REAL_SAMPLES = 12
MAX_DETAIL_SAMPLES = 6
MAX_PLAYER_CANDIDATES = 12
MAX_CATEGORY_SAMPLES = 3
MAX_PLAYER_PER_VIDEO = 4
MAX_MEDIA_CANDIDATES = 6
MAX_PROBE_READ = 16 * 1024
MAX_HLS_PLAYLIST_READ = 8 * 1024
MAX_HLS_SEGMENT_READ = 16 * 1024
MAX_HLS_EXTRA_BYTES = 32 * 1024
MAX_LINES_PER_VIDEO = 3
MAX_EPISODES_PER_LINE = 2
MAX_SOURCE_RUNTIME_SECONDS = 240
MAX_HOME_WARMUP_DETAILS = 2
MAX_CONSECUTIVE_FAILURES = 3
_MISSING = object()


class _SchemaError(ValueError):
    pass


class _StepTimeout(TimeoutError):
    pass


class _ReportedError(Exception):
    def __init__(self, category, message, diagnostic=None):
        super().__init__(message)
        self.category = category
        self.message = message
        self.diagnostic = diagnostic


class _BaseCompatibilityError(_ReportedError):
    def __init__(self, message):
        super().__init__('base_compatibility', message)


class _BoundedLog:
    def __init__(self):
        self.buffer = io.StringIO()
        self.size = 0
        self.truncated = False
        self.lock = threading.Lock()

    def write(self, text):
        with self.lock:
            left = MAX_LOG - self.size
            if left > 0:
                chunk = text[:left]
                self.buffer.write(chunk)
                self.size += len(chunk)
            if len(text) > max(0, left):
                self.truncated = True
        return len(text)

    def text(self):
        with self.lock:
            return self.buffer.getvalue()


class _ThreadStream:
    """Capture only checker threads; a surviving daemon cannot hide UI/test output."""
    def __init__(self, original):
        self.original = original
        self.sinks = {}

    def write(self, text):
        sink = self.sinks.get(threading.get_ident())
        return sink.write(text) if sink else self.original.write(text)

    def flush(self):
        if threading.get_ident() not in self.sinks:
            self.original.flush()

    def __getattr__(self, name):
        return getattr(self.original, name)


_stream_lock = threading.Lock()


def _capture(log):
    streams = []
    with _stream_lock:
        for name in ('stdout', 'stderr'):
            stream = getattr(sys, name)
            if not isinstance(stream, _ThreadStream):
                stream = _ThreadStream(stream)
                setattr(sys, name, stream)
            stream.sinks[threading.get_ident()] = log
            streams.append((name, stream))
    return streams


def _release(streams):
    with _stream_lock:
        for name, stream in streams:
            stream.sinks.pop(threading.get_ident(), None)
            if not stream.sinks and getattr(sys, name) is stream:
                setattr(sys, name, stream.original)


def _timed(fn, timeout, log):
    box = {}
    done = threading.Event()

    def execute():
        streams = _capture(log)
        try:
            box['value'] = fn()
        except BaseException as exc:
            # Exception formatting belongs inside the deadline too.
            box['error'] = _ReportedError(*_classify(exc), diagnostic=_dependency_info(exc))
        finally:
            _release(streams)
            done.set()

    thread = threading.Thread(target=execute, name='spider-check-step', daemon=True)
    thread.start()
    if not done.wait(timeout):
        raise _StepTimeout('每步截止时间 %.3g 秒；已停止后续调用，残留 daemon 由宿主清理进程' % timeout)
    if 'error' in box:
        raise box['error']
    return box.get('value')


def _shim_base():
    """Install only if the real base package is absent; never invent content."""
    try:
        importlib.import_module('base.spider')
        return False, {}
    except ModuleNotFoundError as exc:
        if exc.name not in ('base', 'base.spider'):
            raise
    saved = {key: sys.modules.get(key, _MISSING) for key in ('base', 'base.spider')}
    base = sys.modules.get('base') or types.ModuleType('base')
    mod = types.ModuleType('base.spider')

    class Spider:
        def __init__(self, *args, **kwargs):
            if args or kwargs:
                raise _BaseCompatibilityError(
                    'base.spider 构造契约不匹配：四壳 Spider.__init__() 仅接受 self；extend 应由 init(extend) 处理')
            self.extend = ''

        def init(self, extend=''):
            self.extend = extend

        def getName(self):
            return self.__class__.__name__

        def getDependence(self):
            return []

    for value in Spider.__dict__.values():
        if callable(value):
            value.__sourcecheck_shim__ = True
    mod.Spider = Spider
    mod.BaseSpider = Spider
    # Do not mutate an existing package's attributes: sys.modules is sufficient.
    if saved['base'] is _MISSING:
        base.__path__ = []
        base.spider = mod
    sys.modules['base'] = base
    sys.modules['base.spider'] = mod
    return True, saved


def _dependency_info(exc):
    """Bounded package guidance; the worker never installs packages at runtime."""
    if isinstance(exc, _ReportedError):
        return exc.diagnostic
    if not isinstance(exc, ImportError):
        return None
    try:
        message = str(exc)[:400]
    except BaseException:
        message = ''
    module = getattr(exc, 'name', None)
    if not isinstance(module, str) or not module:
        match = re.search(r"No module named ['\"]([^'\"]+)", message)
        if match:
            module = match.group(1)
        else:
            match = re.search(r"cannot import name ['\"]([^'\"]+)['\"] from ['\"]([^'\"]+)", message)
            module = (match.group(2) + '.' + match.group(1)) if match else ''
    if re.search(r'pycryptodome|cryptodome', message, re.I) and not module:
        module = 'Crypto'
    module = str(module or '未识别模块')[:160]
    root = module.split('.')[0]
    distribution = {'Crypto': 'pycryptodome', 'Cryptodome': 'pycryptodomex',
                    'requests': 'requests', 'certifi': 'certifi',
                    'urllib3': 'urllib3', 'idna': 'idna',
                    'charset_normalizer': 'charset-normalizer',
                    'base': 'Spider 基础兼容层'}.get(root, root)
    if root in ('Crypto', 'Cryptodome'):
        action = ('需打包依赖 %s（导入命名空间 %s）；使用匹配 Android ABI / CPython 版本的 wheel '
                  '重新构建 APK。固定运行时不执行现场 pip 安装；已打包时请检查原生库加载错误。'
                  % (distribution, root))
    elif root == 'base':
        action = ('核对 base.spider 基类和辅助方法；检测器提供 Spider / BaseSpider 最小别名。'
                  '源专用基础模块需随配套文件导入，模拟接口不计真实覆盖。')
    elif root in ('requests', 'certifi', 'urllib3', 'idna', 'charset_normalizer'):
        action = ('固定运行时应随 APK 打包 %s；核对依赖清单后重新构建，检测期间不执行 pip 安装。'
                  % distribution)
    else:
        action = ('请随源导入配套模块 %s；第三方库需打包依赖到 APK，原生扩展须匹配 Android ABI / CPython。'
                  '导入名与发行包名可能不同，请按源说明核对。' % module)
    return {'module': module, 'distribution': distribution[:160], 'next_action': action[:400]}


def _diagnose(result, stage, category, message, action='', dependency=None):
    rows = result.setdefault('diagnostics', [])
    item = {'stage': str(stage)[:64], 'category': str(category)[:64],
            'message': str(message)[:480], 'next_action': str(action)[:400]}
    if dependency:
        item.update(module=dependency['module'], distribution=dependency['distribution'])
    if len(rows) < 32 and item not in rows:
        rows.append(item)


def _classify(exc):
    if isinstance(exc, _ReportedError):
        return exc.category, exc.message
    try:
        text = str(exc)[:400]
    except BaseException:
        text = '(exception message unavailable)'
    msg = '%s: %s' % (type(exc).__name__, text)
    if isinstance(exc, _StepTimeout) or (
            isinstance(exc, TimeoutError) and str(exc).strip().lower() in ('timed out', 'operation timed out')):
        return '超时', msg
    if isinstance(exc, (ImportError, ModuleNotFoundError)):
        info = _dependency_info(exc)
        return '缺依赖', msg + '；缺失模块：' + info['module'] + '；' + info['next_action']
    if isinstance(exc, _SchemaError):
        return '接口异常', msg
    # HTTPError is a URLError subclass. Inspect the status before generic errors.
    status = getattr(exc, 'code', None)
    response = getattr(exc, 'response', None)
    if not isinstance(status, int) and response is not None:
        status = getattr(response, 'status_code', None)
    if isinstance(status, int) and 400 <= status <= 599:
        return ('需配置/登录' if status in (401, 403, 407) else '网络异常'), msg
    if isinstance(exc, (SyntaxError, NameError, AttributeError, TypeError,
                        AssertionError, IndexError, KeyError)):
        return '代码异常', msg
    low = msg.lower()
    if isinstance(exc, (socket.timeout, TimeoutError, urllib.error.URLError,
                        ConnectionError, socket.gaierror, http.client.HTTPException)) or 'timeout' in type(exc).__name__.lower() or any(
            term in low for term in ('timed out', 'connectionerror', 'sslerror',
                                     'proxyerror', 'name resolution', 'network unreachable')):
        return '网络异常', msg
    if re.search(r'登录|会员|需.*配置|缺.*配置|missing.*(?:token|cookie|config)|'
                 r'(?:token|cookie|config|credential).*(?:missing|required|expired|invalid)|'
                 r'login required|authentication|unauthenticated', low):
        return '需配置/登录', msg
    return '代码异常', msg


def _normal(value):
    if isinstance(value, (bytes, bytearray)):
        if len(value) > MAX_RETURN:
            raise _SchemaError('JSON 返回超过 512 KiB 字节上限')
        try:
            value = bytes(value).decode('utf-8-sig')
        except UnicodeError as exc:
            raise _SchemaError('JSON 字节返回不是 UTF-8') from exc
    if isinstance(value, str):
        if len(value) > MAX_RETURN:
            raise _SchemaError('JSON 返回超过 512 KiB 字符上限')
        try:
            value = json.loads(value.lstrip('\ufeff'))
        except (ValueError, TypeError) as exc:
            raise _SchemaError('返回不是有效 JSON object') from exc
    if not isinstance(value, dict):
        raise _SchemaError('返回必须是 dict 或 JSON object 字符串，实际为 ' + type(value).__name__)
    if len(value) > 100:
        raise _SchemaError('返回对象字段过多')
    return value


def _text(value, label, empty=False, limit=MAX_TEXT):
    if not isinstance(value, str) or (not empty and not value.strip()) or len(value) > limit:
        raise _SchemaError(label + ' 必须是%s字符串且在长度上限内' % ('可空' if empty else '非空'))
    return str(value)


def _identifier(value, label):
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise _SchemaError(label + ' 必须是非空字符串或整数')
    return _text(str(value), label, limit=8192)


def _compat_warning(warnings, field, reason):
    if warnings is None:
        return
    item = {'field': field, 'reason': reason}
    if len(warnings) < 12 and item not in warnings:
        warnings.append(item)


def _display_name(value, field, warnings):
    # Labels are not request IDs. Preserve an absent label instead of fabricating one.
    if not isinstance(value, str) or not value.strip():
        _compat_warning(warnings, field, '展示名称缺失或为空；保留真实 ID，不以展示字段阻断链路')
        return ''
    return _text(value, field, limit=8192)


def _rows(data, detail=False, warnings=None):
    rows = data.get('list')
    if not isinstance(rows, list) or len(rows) > MAX_ROWS:
        raise _SchemaError('list 必须是数组，最多 1000 项')
    clean = []
    for row in rows:
        if not isinstance(row, dict):
            raise _SchemaError('list 每项必须是 object')
        vod_id = _identifier(row.get('vod_id'), 'vod_id')
        vod_name = _display_name(row.get('vod_name'), 'vod_name', warnings)
        item = {'vod_id': vod_id, 'vod_name': vod_name}
        if detail:
            for key in ('vod_play_from', 'vod_play_url'):
                item[key] = _text(row.get(key, ''), key, empty=True)
            _playlist(item, warnings)
        if len(clean) < MAX_REAL_SAMPLES:
            clean.append(item)
        elif detail and not _playlist(clean[0]) and _playlist(item):
            clean[0] = item
    for key in ('page', 'pagecount', 'limit', 'total'):
        if key in data:
            value = data[key]
            valid = (not isinstance(value, bool) and isinstance(value, (int, str))
                     and len(str(value)) <= 12 and str(value).isdigit()
                     and int(value) >= (1 if key == 'page' else 0))
            if not valid:
                _compat_warning(warnings, key, '分页统计字段格式异常；当前仅使用源实际返回的真实影片 ID')
    return clean


def _listing(value, home=False, detail=False):
    data = _normal(value)
    warnings = []
    if home:
        if 'class' not in data and 'list' not in data:
            raise _SchemaError('首页必须包含 class 或 list')
        classes = data.get('class', [])
        if not isinstance(classes, list) or len(classes) > MAX_ROWS:
            raise _SchemaError('class 必须是数组，最多 1000 项')
        clean_classes = []
        for row in classes:
            if not isinstance(row, dict):
                raise _SchemaError('class 每项必须是 object')
            type_id = _identifier(row.get('type_id'), 'type_id')
            type_name = _display_name(row.get('type_name'), 'type_name', warnings)
            if len(clean_classes) < MAX_CATEGORY_SAMPLES:
                clean_classes.append({'type_id': type_id, 'type_name': type_name})
        result = {'class': clean_classes,
                  'list': _rows(data, warnings=warnings) if 'list' in data else []}
    else:
        result = {'list': _rows(data, detail, warnings)}
    if warnings:
        result['_warnings'] = warnings
    return result


def _play_lines(row, warnings=None):
    flags, urls = row.get('vod_play_from', ''), row.get('vod_play_url', '')
    _text(flags, 'vod_play_from', empty=True)
    _text(urls, 'vod_play_url', empty=True)
    if not flags and not urls:
        return []
    if not flags.strip() or not urls.strip():
        raise _SchemaError('vod_play_from / vod_play_url 必须同时提供')
    groups, sources = urls.split('$$$'), flags.split('$$$')
    if len(groups) != len(sources) or len(groups) > 128:
        raise _SchemaError('$$$ 播放线路数量不匹配或超过 128')
    lines = []
    for flag, group in zip(sources, groups):
        _text(flag, '播放线路', empty=True, limit=8192)
        if not flag.strip() or not group.strip():
            _compat_warning(warnings, 'vod_play_url', '跳过空播放线路，继续其它真实线路')
            continue
        episodes = group.split('#')
        if len(episodes) > MAX_ROWS:
            raise _SchemaError('单线路剧集超过 1000 项')
        valid = []
        for episode in episodes:
            title, separator, play_id = episode.partition('$')
            if not separator or not play_id.strip():
                _compat_warning(warnings, 'vod_play_url', '跳过空或格式不全的剧集，不生成播放 ID')
                continue
            _text(title, '剧集名称', empty=True, limit=8192)
            _text(play_id, '播放ID')
            valid.append((flag, play_id))
        if valid:
            lines.append(valid)
    return lines


def _playlist(row, warnings=None):
    lines = _play_lines(row, warnings)
    return lines[0][0] if lines else None


def _play_samples(row):
    """Sample valid actual episodes, without letting an empty entry erase a line."""
    lines = [line[:MAX_EPISODES_PER_LINE] for line in _play_lines(row)[:MAX_LINES_PER_VIDEO]]
    return [line[i] for i in range(MAX_EPISODES_PER_LINE) for line in lines if i < len(line)]


def _fair_samples(pools):
    """Give each actual origin a slot; a large home list cannot starve categories."""
    chosen, seen = [], set()
    for index in range(MAX_REAL_SAMPLES):
        for origin, rows in pools:
            if index >= len(rows):
                continue
            vod_id = rows[index]['vod_id']
            if str(vod_id) not in seen:
                chosen.append((vod_id, origin))
                seen.add(str(vod_id))
                if len(chosen) == MAX_REAL_SAMPLES:
                    return chosen
    return chosen


def _detail(value):
    return _listing(value, detail=True)


def _player(value):
    data = _normal(value)
    for key in ('parse', 'jx'):
        if key == 'parse' or key in data:
            if type(data.get(key)) not in (int, str) or data.get(key) not in (0, 1, '0', '1'):
                raise _SchemaError(key + ' 必须是 0 或 1')
    url = _text(data.get('url'), 'player url')
    try:
        parsed = urllib.parse.urlsplit(url)
        if (not parsed.scheme or re.search(r'[\x00-\x20]', url)
                or (parsed.scheme in ('http', 'https') and not parsed.hostname)):
            raise ValueError('missing scheme/host or whitespace')
        if parsed.scheme in ('http', 'https'):
            parsed.port
    except ValueError as exc:
        raise _SchemaError('player url 不是有效播放 URI') from exc
    headers = data.get('header', {})
    if isinstance(headers, str):
        try:
            headers = json.loads(headers)
        except (TypeError, ValueError) as exc:
            raise _SchemaError('header 字符串必须是 JSON object') from exc
    if headers is None:
        headers = {}
    if not isinstance(headers, dict) or len(headers) > 64:
        raise _SchemaError('header 必须是至多 64 项的 object')
    for key, value in headers.items():
        _text(key, 'header key', limit=256)
        _text(value, 'header value', empty=True, limit=8192)
        if '\r' in key + value or '\n' in key + value:
            raise _SchemaError('header 含换行符')
    return {'parse': data['parse'], 'jx': data.get('jx', 0),
            'url': url, 'header': dict(headers)}


def _site_origin(source):
    """Metadata only. Never send an unrelated site-origin request."""
    try:
        tree = source if isinstance(source, ast.AST) else ast.parse(source)
        for node in ast.walk(tree):
            if not isinstance(node, (ast.Assign, ast.AnnAssign)):
                continue
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(t, ast.Name) and re.search(r'host|site|api|base|home|url', t.id, re.I)
                   for t in targets) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                url = urllib.parse.urlsplit(node.value.value.strip())
                if url.scheme in ('http', 'https') and url.hostname:
                    return urllib.parse.urlunsplit((url.scheme, url.netloc, '/', '', ''))[:512]
    except Exception:
        pass
    return ''


def _call(obj, name, **values):
    fn = getattr(obj, name, None)
    if not callable(fn):
        raise AttributeError('缺少接口 ' + name)
    canonical = {
        'init': [values.get('extend', '')], 'getName': [], 'homeContent': [True],
        'homeVideoContent': [], 'categoryContent': [values.get('tid'), '1', True, {}],
        'searchContent': [values.get('keyword'), False, '1'],
        'detailContent': [[values.get('vod_id')]],
        'playerContent': [values.get('flag'), values.get('play_id'), []], 'destroy': []}
    positional = canonical[name]
    named = dict(values, filter=True, quick=False, pg='1', page='1', vipFlags=[])
    named.update(key=values.get('keyword'), wd=values.get('keyword'),
                 q=values.get('keyword'), search_key=values.get('keyword'),
                 ids=[values.get('vod_id')],
                 typeid=values.get('tid'), type_id=values.get('tid'),
                 cid=values.get('tid'), category_id=values.get('tid'),
                 pageNo='1', page_no='1', page_index='1', vipflags=[], vip_flags=[])
    if name == 'playerContent':
        named['id'] = values.get('play_id')
    if name == 'categoryContent':
        named['extend'] = {}
    try:
        signature = inspect.signature(fn)
    except (TypeError, ValueError):
        return fn(*positional)
    args, kwargs, index = [], {}, 0
    for param in signature.parameters.values():
        if param.kind == param.VAR_KEYWORD:
            continue
        if param.kind == param.VAR_POSITIONAL:
            args.extend(positional[index:])
            continue
        if param.name in named:
            value = named[param.name]
        elif index < len(positional) and param.kind != param.KEYWORD_ONLY:
            value = positional[index]
        elif param.default is not param.empty:
            if param.kind == param.KEYWORD_ONLY:
                continue
            value = param.default
        else:
            raise TypeError('接口 %s 的必需参数 %s 不受支持' % (name, param.name))
        if param.kind == param.KEYWORD_ONLY:
            kwargs[param.name] = value
        else:
            args.append(value)
            index += 1
    return fn(*args, **kwargs)


def _hls_first_reference(payload, base_url, want_segment):
    lines = [line.strip() for line in payload.splitlines() if line.strip()]
    expecting_segment = False
    expecting_variant = False
    for line in lines:
        if line.startswith(b'#EXTINF:'):
            if not re.match(rb'^#EXTINF:[0-9]+(?:\.[0-9]+)?,', line):
                continue
            expecting_segment = True
            expecting_variant = False
        elif line.startswith(b'#EXT-X-STREAM-INF:'):
            if not re.search(rb'(?:^|,)BANDWIDTH=[1-9][0-9]*(?:,|$)', line.partition(b':')[2]):
                continue
            expecting_variant = True
            expecting_segment = False
        elif not line.startswith(b'#'):
            if (want_segment and expecting_segment) or (not want_segment and expecting_variant):
                try:
                    uri = line.decode('utf-8')
                    if re.search(r'[\x00-\x20<>"]', uri):
                        return None
                    parsed = urllib.parse.urlsplit(urllib.parse.urljoin(base_url, uri))
                    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
                        return None
                    parsed.port
                    return urllib.parse.urlunsplit(parsed)
                except (UnicodeError, ValueError):
                    return None
            expecting_segment = expecting_variant = False
    return None


def _bounded_hls_get(url, headers, timeout, limit, budget):
    remaining = MAX_HLS_EXTRA_BYTES - budget.get('hls_extra_bytes', 0)
    limit = min(limit, remaining)
    if limit <= 0:
        return None, None, 'budget_exhausted', 'unknown'
    request_headers = {k: v for k, v in headers.items() if k.lower() != 'range'}
    request_headers['Range'] = 'bytes=0-%d' % (limit - 1)
    request = urllib.request.Request(url, headers=request_headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = response.getcode()
            chunk = response.read(limit)
            mime = response.headers.get('Content-Type', '').split(';', 1)[0].strip().lower()
            mime = mime[:96] if re.fullmatch(r'[a-z0-9.+-]+/[a-z0-9.+-]+', mime) else 'unknown'
            budget['hls_extra_bytes'] = budget.get('hls_extra_bytes', 0) + len(chunk)
            if status not in (200, 206):
                return status, chunk, 'http_%d' % status, mime
            if not chunk:
                return status, chunk, 'empty', mime
            if mime in ('text/html', 'application/json') or chunk[:32].lstrip().lower().startswith((b'<html', b'<!doctype', b'{', b'[')):
                return status, chunk, 'not_media', mime
            return status, chunk, '', mime
    except urllib.error.HTTPError as exc:
        return exc.code, b'', 'http_%d' % exc.code, 'unknown'
    except BaseException as exc:
        return None, b'', ('timeout' if isinstance(exc, (TimeoutError, socket.timeout)) else 'network_error'), 'unknown'


def _probe_hls_segment(manifest_url, manifest_bytes, headers, timeout, budget, probe):
    probe.update(hls_segment_requested=True, hls_segment_http_status=None,
                 hls_segment_bytes_read=0, hls_segment_valid=False,
                 hls_segment_error_kind='', hls_segment_content_type='unknown')
    playlist_url = manifest_url
    playlist = manifest_bytes
    segment_url = _hls_first_reference(playlist, playlist_url, True)
    if segment_url is None:
        variant_url = _hls_first_reference(playlist, playlist_url, False)
        if variant_url is None:
            probe['hls_segment_error_kind'] = 'no_segment_uri'
            return
        status, playlist, error, variant_mime = _bounded_hls_get(
            variant_url, headers, timeout, MAX_HLS_PLAYLIST_READ, budget)
        if error:
            probe['hls_segment_http_status'] = status
            probe['hls_segment_error_kind'] = 'variant_' + error
            return
        playlist_url = variant_url
        segment_url = _hls_first_reference(playlist, playlist_url, True)
        if segment_url is None:
            probe['hls_segment_http_status'] = status
            probe['hls_segment_error_kind'] = 'variant_no_segment_uri'
            return
    status, chunk, error, mime = _bounded_hls_get(
        segment_url, headers, timeout, MAX_HLS_SEGMENT_READ, budget)
    probe['hls_segment_http_status'] = status
    probe['hls_segment_bytes_read'] = len(chunk or b'')
    probe['hls_segment_error_kind'] = error
    probe['hls_segment_content_type'] = mime
    probe['hls_segment_valid'] = bool(not error and chunk and mime not in ('text/html', 'application/json'))
    if chunk:
        probe['hls_segment_container'] = ('transport_stream' if chunk.startswith(b'G') else
                                          'fmp4_fragment' if b'moof' in chunk[:64] else 'opaque_bytes')


def _stream_probe(player, timeout, byte_limit=MAX_STREAM, budget=None, deep_media=False):
    probe = {'http_status': None, 'content_type': 'unknown', 'container': 'unknown',
             'bytes_read': 0, 'valid': False, 'error_kind': ''}
    if budget is not None:
        records = budget.setdefault('http_probes', [])
        if len(records) < MAX_MEDIA_CANDIDATES:
            records.append(probe)
    try:
        return _stream_probe_body(player, timeout, byte_limit, budget, probe, deep_media)
    except urllib.error.HTTPError as exc:
        probe['http_status'] = exc.code
        probe['error_kind'] = 'http_' + str(exc.code)
        raise
    except _SchemaError:
        probe['error_kind'] = 'invalid_media'
        raise
    except BaseException as exc:
        probe['error_kind'] = 'timeout' if isinstance(exc, (TimeoutError, socket.timeout)) else 'network_error'
        raise


def _stream_probe_body(player, timeout, byte_limit, budget, probe, deep_media=False):
    url = player['url']
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        raise _SchemaError('流探测仅接受 HTTP(S) 地址')
    headers = dict(player.get('header', {}))
    # Case-insensitive override: never inherit an unbounded caller Range.
    headers = {k: v for k, v in headers.items() if k.lower() != 'range'}
    byte_limit = min(MAX_STREAM, max(1, int(byte_limit)))
    headers['Range'] = 'bytes=0-%d' % (byte_limit - 1)
    headers.setdefault('User-Agent', 'SourceCheck/3')
    header_names = {str(name).lower() for name in headers}
    probe['request_header_presence'] = {
        name: name in header_names for name in ('referer', 'origin', 'user-agent', 'cookie', 'range')}
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        status = response.getcode()
        probe['http_status'] = status
        mime = response.headers.get('Content-Type', '').split(';', 1)[0].strip().lower()
        probe['content_type'] = mime[:96] if re.fullmatch(r'[a-z0-9.+-]+/[a-z0-9.+-]+', mime) else 'unknown'
        final_url = response.geturl()
        if status not in (200, 206):
            raise _SchemaError('流返回 HTTP %s，预期 200/206' % status)
        chunk = response.read(byte_limit)
        if budget is not None:
            budget['media_bytes'] += len(chunk)
        probe['bytes_read'] = len(chunk)
        content_type = response.headers.get('Content-Type', '').lower()
    if not chunk:
        raise _SchemaError('HTTP 流响应为空')
    prefix = chunk.lstrip(b'\xef\xbb\xbf \r\n\t')
    hls = prefix.splitlines()[:1] == [b'#EXTM3U']
    if hls:
        lines = [line.strip() for line in prefix.splitlines()[1:] if line.strip()]
        expecting_uri, uri_line = False, None
        for line in lines:
            if line.startswith(b'#EXTINF:'):
                if not re.match(rb'^#EXTINF:[0-9]+(?:\.[0-9]+)?,', line):
                    raise _SchemaError('HLS EXTINF 时长格式无效')
                expecting_uri = True
            elif line.startswith(b'#EXT-X-STREAM-INF:'):
                attributes = line.partition(b':')[2]
                if not re.search(rb'(?:^|,)BANDWIDTH=[1-9][0-9]*(?:,|$)', attributes):
                    raise _SchemaError('HLS 变体缺少有效 BANDWIDTH')
                expecting_uri = True
            elif not line.startswith(b'#'):
                if not expecting_uri:
                    raise _SchemaError('HLS URI 缺少配对媒体/变体标签')
                uri_line = line
                break
        if uri_line is None:
            raise _SchemaError('HLS 清单没有有效媒体/变体 URI 条目')
        try:
            uri = uri_line.decode('utf-8')
            if re.search(r'[\x00-\x20<>\"]', uri):
                raise ValueError('invalid characters in HLS URI')
            entry = urllib.parse.urlsplit(urllib.parse.urljoin(final_url, uri))
            if entry.scheme not in ('http', 'https') or not entry.hostname:
                raise ValueError('invalid HLS URI')
            entry.port
        except (UnicodeError, ValueError) as exc:
            raise _SchemaError('HLS 清单的媒体/变体 URI 无效') from exc
    if (('mpegurl' in content_type or parsed.path.lower().endswith('.m3u8')) and not hls
            or 'text/html' in content_type or 'application/json' in content_type
            or prefix[:20].lower().startswith((b'<html', b'<!doctype', b'{', b'['))):
        raise _SchemaError('HTTP 响应不是媒体流/有效 HLS 清单')
    # A generic binary MIME type also serves errors/downloads, not just media.
    # Require recognizable container bytes when the server gives no media MIME.
    signature = (
        len(chunk) >= 12 and chunk[4:8] == b'ftyp'
        or len(chunk) >= 9 and chunk.startswith(b'FLV\x01')
        or len(chunk) >= 27 and chunk.startswith(b'OggS\x00')
        or len(chunk) >= 10 and chunk.startswith(b'ID3') and chunk[3] in (2, 3, 4)
        or len(chunk) >= 12 and chunk.startswith(b'RIFF') and chunk[8:12] in (b'WAVE', b'AVI ')
        or len(chunk) >= 377 and all(chunk[i] == 0x47 for i in (0, 188, 376))
        or len(chunk) >= 389 and all(chunk[i] == 0x47 for i in (4, 196, 388))
        or len(chunk) >= 4 and chunk.startswith(b'\x1a\x45\xdf\xa3')
        or len(chunk) >= 4 and chunk.startswith(b'fLaC'))
    media = hls or content_type.startswith(('video/', 'audio/')) or signature
    if not media:
        raise _SchemaError('HTTP 响应缺少可识别媒体类型/签名')
    probe.update(valid=True, error_kind='', container=('hls_manifest' if hls else
        'mp4' if chunk[4:8] == b'ftyp' else 'flv' if chunk.startswith(b'FLV') else
        'ogg' if chunk.startswith(b'OggS') else 'id3_audio' if chunk.startswith(b'ID3') else
        'riff_av' if chunk.startswith(b'RIFF') else 'ebml' if chunk.startswith(b'\x1a\x45\xdf\xa3') else
        'flac' if chunk.startswith(b'fLaC') else 'transport_stream' if signature else 'media_mime'))
    if hls and deep_media and budget is not None:
        _probe_hls_segment(final_url, chunk, headers, timeout, budget, probe)
    suffix = ''
    if hls:
        suffix = '（HLS 清单）'
        if probe.get('hls_segment_requested'):
            suffix += '；首分片HTTP%s，读取%s字节%s' % (
                probe.get('hls_segment_http_status') or '无响应',
                probe.get('hls_segment_bytes_read', 0),
                '通过' if probe.get('hls_segment_valid') else '未通过')
        else:
            suffix += '；未请求分片'
    suffix += '；未验证解码'
    return 'HTTP %s；限量读取 %s 字节%s' % (status, len(chunk), suffix)


class _Run:
    def __init__(self, result, timeout):
        self.result = result
        self.timeout = timeout
        self.log = _BoundedLog()
        self.errors = []
        self.optional_errors = []
        self.incomplete = False
        self.timed_out = False
        self.deadline = time.monotonic() + MAX_SOURCE_RUNTIME_SECONDS

    def record(self, stage, status, detail, ms=0, category=''):
        if len(self.result['checks']) < 128:
            check = {'stage': stage, 'step': stage, 'status': status,
                     'detail': str(detail)[:480], 'ms': ms}
            if category:
                check['category'] = category
            self.result['checks'].append(check)

    def skip(self, stage, reason, required=True):
        self.record(stage, '未覆盖', reason)
        if required:
            self.incomplete = True

    def attempt(self, stage, fn, optional=False):
        began = time.monotonic()
        try:
            remaining = self.deadline - began
            if remaining <= 0:
                raise _StepTimeout('单源总预算 %d 秒已耗尽' % MAX_SOURCE_RUNTIME_SECONDS)
            value = _timed(fn, min(self.timeout, remaining), self.log)
        except BaseException as exc:
            category, message = _classify(exc)
            media_403 = stage == 'playback' and category == '需配置/登录' and bool(
                re.search(r'HTTP(?: Error)?\s*403\b', message, re.I))
            if media_403:
                category = '媒体访问受限'
                message = '媒体 HTTP 403 访问受限；' + message
            if not optional or (category == '超时' and stage != 'searchContent'):
                self.errors.append((category, stage + '：' + message))
            else:
                self.optional_errors.append((category, stage + '：' + message))
            dependency = _dependency_info(exc)
            action = ('核对 playerContent 返回的 Referer/User-Agent、播放地址时效与服务端访问规则；'
                      '单次403不代表账号缺失。') if media_403 else (
                          '四壳 base.spider.Spider.__init__() 仅接受 self；将 extend 写入 init(extend)，'
                          '并随源导入实际配套模块。' if category == 'base_compatibility' else
                          dependency['next_action'] if dependency else '')
            _diagnose(self.result, stage, category, message, action, dependency)
            check_status = ('环境异常' if category in ('base_compatibility', '媒体访问受限') else
                            '超时' if category == '超时' else
                            '警告' if optional else '失效')
            self.record(stage, check_status,
                        category + ' · ' + message,
                        int((time.monotonic() - began) * 1000), category)
            if isinstance(exc, _StepTimeout):
                self.timed_out = True
                if not (optional and stage == 'searchContent'):
                    raise
            elif category == '超时':
                self.timed_out = True
                if not (optional and stage == 'searchContent'):
                    raise _StepTimeout(message) from exc
            return _MISSING
        self.record(stage, '通过', '实际调用并验证返回', int((time.monotonic() - began) * 1000))
        return value

    def empty(self, stage, detail, required=True):
        self.skip(stage, detail, required)
        # The invocation succeeded, but it did not exercise usable source data.
        self.result['coverage'][stage] = False


def _read_compile(path, name):
    with open(path, 'rb') as stream:
        raw = stream.read(MAX_SOURCE + 1)
    if len(raw) > MAX_SOURCE:
        raise _SchemaError('源文件超过 8 MiB')
    source = raw.decode('utf-8-sig')
    tree = ast.parse(source, filename=name)
    code = compile(tree, name, 'exec')
    import hashlib
    return code, tree, _site_origin(tree), hashlib.sha256(raw).hexdigest()


def _source_environment(tree, source_path):
    """Static import preflight; never imports or executes source-owned modules."""
    import importlib.machinery
    folder = os.path.dirname(os.path.abspath(source_path))
    imports = set()
    relative = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name:
                    imports.add(alias.name.split('.')[0])
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                relative.add('.' * node.level + (node.module or ''))
            elif node.module:
                imports.add(node.module.split('.')[0])
    stdlib = set(getattr(sys, 'stdlib_module_names', ()))
    records, unresolved = [], []
    for root in sorted(imports)[:64]:
        if root in stdlib or root in sys.builtin_module_names:
            state = 'stdlib'
        elif root == 'base':
            local = (os.path.isfile(os.path.join(folder, 'base.py')) or
                     os.path.isfile(os.path.join(folder, 'base', '__init__.py')) or
                     os.path.isfile(os.path.join(folder, 'base', 'spider.py')))
            try:
                found = importlib.machinery.PathFinder.find_spec(root, sys.path) is not None
            except (ImportError, AttributeError, ValueError):
                found = False
            state = 'companion' if local else 'runtime_or_shim' if found else 'base_compatibility_candidate'
            if state == 'base_compatibility_candidate':
                unresolved.append(root)
        else:
            local = (os.path.isfile(os.path.join(folder, root + '.py')) or
                     os.path.isfile(os.path.join(folder, root, '__init__.py')))
            if local:
                state = 'companion'
            else:
                try:
                    found = importlib.machinery.PathFinder.find_spec(root, sys.path) is not None
                except (ImportError, AttributeError, ValueError):
                    found = False
                state = 'runtime_module' if found else 'unresolved_candidate'
                if not found:
                    unresolved.append(root)
        records.append({'module': root[:120], 'state': state})
    def dependency_label(value):
        label = str(value)
        if re.search(r'\b[a-zA-Z][a-zA-Z0-9+.-]*://|\bwww\.', label) or label.startswith('//'):
            return '<dependency-url>'
        return label[:120]

    declared, declared_dynamic = [], False
    for cls in (node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'Spider'):
        method = next((node for node in cls.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                       and node.name == 'getDependence'), None)
        if method is None:
            continue
        returns = [node.value for node in method.body if isinstance(node, ast.Return) and node.value is not None]
        if not returns:
            declared_dynamic = True
            break
        try:
            value = ast.literal_eval(returns[-1])
        except (ValueError, TypeError):
            declared_dynamic = True
            break
        if value in (None, '', (), []):
            declared = []
        elif isinstance(value, str):
            declared = [{'name': dependency_label(value), 'kind': 'declared'}]
        elif isinstance(value, (list, tuple)):
            for item in value[:32]:
                if isinstance(item, str):
                    declared.append({'name': dependency_label(item), 'kind': 'declared'})
                elif isinstance(item, dict):
                    name = next((item.get(key) for key in ('name', 'id', 'key', 'type')
                                 if isinstance(item.get(key), (str, int))), 'unnamed')
                    declared.append({'name': dependency_label(name), 'kind': 'declared'})
                else:
                    declared.append({'name': type(item).__name__, 'kind': 'declared_unknown'})
        else:
            declared_dynamic = True
        break
    return {'python_version': '%d.%d' % sys.version_info[:2],
            'import_scan_complete': len(imports) <= 64,
            'imports': records,
            'unresolved_import_candidates': unresolved,
            'relative_imports': sorted(relative)[:32],
            'getDependence_declared': declared,
            'getDependence_is_dynamic': declared_dynamic,
            'getDependence_available': any(isinstance(node, ast.FunctionDef) and node.name == 'getDependence'
                                           for cls in tree.body if isinstance(cls, ast.ClassDef) and cls.name == 'Spider'
                                           for node in cls.body),
            'source_folder': os.path.basename(folder)[:120],
            'note': '静态import候选及字面量getDependence声明；非静态声明不执行。候选不代表必需，实际导入结果与运行诊断为准。'}


def _run_file_impl(path, name='', extend='', keyword='', mode='full', timeout=30, playback=True, deep_media=False):
    started = time.monotonic()
    result = {'name': str(name or os.path.basename(path))[:160], 'status': '失效',
              'category': '', 'detail': '', 'checks': [], 'evidence': '',
              'elapsed_ms': 0, 'site': '', 'mode': mode, 'checker_version': CHECKER_VERSION,
              'diagnostics': [], 'next_action': '', 'search_candidates': [], 'optional_checks': {},
              'coverage': {key: False for key in CORE + ('homeVideoContent', 'playback')}}
    try:
        timeout = float(timeout)
        if not 0 < timeout <= 300 or mode not in ('full', 'quick', 'static'):
            raise ValueError('mode 应为 full/quick/static，每步超时应大于 0 且至多 300 秒')
    except (TypeError, ValueError, OverflowError) as exc:
        result.update(category='需配置/登录', detail=str(exc)[:480],
                      next_action='核对检测模式和每步超时配置后重试。')
        _diagnose(result, '检测配置', '需配置/登录', result['detail'], result['next_action'])
        return _next_action(result)
    result['playback_requested'] = bool(playback)
    result['deep_media_requested'] = bool(deep_media and playback and mode == 'full')
    result['sampling'] = {'categories_attempted': 0, 'details_attempted': 0,
                          'players_attempted': 0, 'media_attempted': 0, 'media_bytes': 0,
                          'hls_extra_bytes': 0, 'hls_segments_requested': False,
                          'origins_attempted': [], 'limits_reached': [], 'stop_reasons': []}
    run = _Run(result, timeout)
    previous_socket_timeout = socket.getdefaulttimeout()
    socket.setdefaulttimeout(max(0.01, timeout * 0.8))
    old_path = list(sys.path)
    saved_base = {}
    module_name = '_spider_check_' + str(time.monotonic_ns())
    obj = None
    shim = False
    methods = {}

    def available(method, required=True):
        implemented, simulated = methods.get(method, (False, False))
        if not implemented:
            run.skip(method, '源未实现此接口', required)
            return False
        if simulated:
            run.skip(method, 'base 最小模拟接口，不计入源真实覆盖', required)
            return False
        return True

    def call(method, validator=None, optional=False, **values):
        def invoke():
            value = _call(obj, method, **values)
            return validator(value) if validator else value
        value = run.attempt(method, invoke, optional=optional)
        if value is not _MISSING:
            result['coverage'][method] = True
            if isinstance(value, dict):
                warnings = result.setdefault('compatibility_warnings', [])
                for warning in value.pop('_warnings', [])[:12]:
                    item = {'stage': method, 'field': str(warning.get('field', ''))[:80],
                            'reason': str(warning.get('reason', ''))[:240]}
                    if item not in warnings and len(warnings) < 24:
                        warnings.append(item)
                        run.record('兼容提示', '提示', '%s · %s：%s' % (
                            method, item['field'], item['reason']))
        return value

    try:
        compiled = run.attempt('语法', lambda: _read_compile(path, result['name']))
        if compiled is _MISSING:
            if run.errors and 'SyntaxError:' in run.errors[0][1]:
                run.errors[0] = ('代码异常', '语法错误：' + run.errors[0][1])
            return result
        code, tree, site, source_sha256 = compiled
        result['source_sha256'] = source_sha256
        result['environment_requirements'] = _source_environment(tree, path)
        unresolved = result['environment_requirements']['unresolved_import_candidates']
        if unresolved:
            run.record('运行环境预检', '提示', '静态导入候选尚未解析：' + ', '.join(unresolved[:12]) + '；可能是可选或动态依赖，仍以实际导入结果为准')
        if not any(isinstance(node, ast.ClassDef) and node.name == 'Spider' for node in tree.body):
            result.update(status='需确认', category='非Spider源', detail='未找到顶层 class Spider')
            return result
        result['site'] = site
        if mode == 'static':
            run.record('Spider类', '通过', '定义存在；未导入或调用任何源代码')
            for method in CORE + ('homeVideoContent', 'playback'):
                run.skip(method, 'static：未执行动态接口', False)
            result.update(status='静态通过', category='静态检查',
                          detail='仅语法与 Spider 类存在；全部动态链路未覆盖')
            return result

        def load():
            nonlocal shim, saved_base, methods
            folder = os.path.dirname(os.path.abspath(path))
            if folder not in sys.path:
                sys.path.insert(0, folder)
            needs_base = any(
                isinstance(node, ast.ImportFrom) and node.module in ('base', 'base.spider')
                or isinstance(node, ast.Import) and any(alias.name in ('base', 'base.spider') for alias in node.names)
                for node in ast.walk(tree))
            if needs_base:
                shim, saved_base = _shim_base()
                result['base_shim_used'] = shim
            spec = importlib.util.spec_from_file_location(module_name, path)
            if spec is None or spec.loader is None:
                raise ImportError('Python 模块加载器不可用')
            module = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = module
            exec(code, module.__dict__)
            cls = getattr(module, 'Spider', None)
            if not callable(cls):
                raise _SchemaError('模块没有可实例化的 Spider 类')
            instance = cls()
            for method in CORE + ('homeVideoContent', 'destroy'):
                fn = getattr(instance, method, None)
                methods[method] = (callable(fn), bool(getattr(fn, '__sourcecheck_shim__', False)))
            return instance

        obj = run.attempt('模块加载', load)
        if shim:
            run.record('base兼容', '模拟', '四壳 Spider / BaseSpider 最小兼容层；构造仅接受 self，extend 由 init(extend) 处理；模拟方法不计内容覆盖')
        if obj is _MISSING:
            obj = None
            return result
        if available('init'):
            initialized = call('init', lambda value: None, extend=extend)
            if initialized is _MISSING:
                for method in CORE[1:]:
                    run.skip(method, '初始化失败，未继续依赖初始化状态的调用')
                return result
        if available('getName', False):
            call('getName', lambda value: _text(value, 'getName', limit=256), optional=True)
        else:
            _diagnose(result, 'getName', '元数据警告', '描述名称接口未实现或来自兼容模拟；不据此判定内容源失效。',
                      '需要完整壳契约兼容时补充 getName；内容接口判定独立保留。')
        pools = []
        counters = result['sampling']
        failures = {'categoryContent': [], 'detailContent': [], 'playerContent': [], 'playback': []}
        attempted_ids, probed_urls = set(), set()
        detail_valid = False
        player_valid = False
        media_valid = False
        player_available = False
        detail_available = False
        parser_seen = False
        non_http_seen = False

        def collect(data, origin):
            rows = data.get('list', [])[:MAX_REAL_SAMPLES]
            if rows:
                pools.append((origin, rows))

        def optional_call(method, validator=None, _origin='', **values):
            before = len(run.optional_errors)
            value = call(method, validator, optional=True, **values)
            recent = run.optional_errors[before:]
            failures.setdefault(method, []).extend(recent)
            if value is _MISSING and recent:
                failed(method, recent[-1][0], recent[-1][1], _origin)
            return value

        streaks, stopped_stages = {}, set()

        def failed(stage, category, message, origin=''):
            # A repeated failure in one origin must not suppress another real origin.
            import hashlib
            message = str(message)
            normalized = re.sub(r'https?://[^\s\'\"<>]+', '<url>', message)
            normalized = re.sub(r'\b(?:sample|home|category|search|video|vod|detail|play|episode|id)(?:[-_]\w+|\d+)\b',
                                '<id>', normalized, flags=re.I)
            normalized = re.sub(r'\b[0-9a-fA-F]{16,}\b', '<opaque>', normalized)
            status = re.search(r'\b([45]\d\d)\b', normalized)
            if status and ('HTTP' in normalized or 'http' in normalized):
                cause = '%s:HTTP %s' % (category, status.group(1))
            else:
                normalized = re.sub(r"(['\"])(.*?)\1", '<value>', normalized)
                normalized = re.sub(r'\b\d{4,}\b', '<number>', normalized)
                exception = re.search(r'(\w+(?:Error|Exception|Timeout)):', normalized)
                label = exception.group(1) if exception else 'candidate'
                field = next((key for key in ('vod_play_url', 'vod_play_from', '播放ID',
                                              'vod_id', 'vod_name', 'parse', 'header', 'list')
                              if key in normalized), '')
                digest = hashlib.sha256(normalized.encode('utf-8')).hexdigest()[:12]
                cause = '%s:%s%s:%s' % (category, label, '/' + field if field else '', digest)
            key = (stage, str(origin or ''))
            previous, count = streaks.get(key, ('', 0))
            count = count + 1 if previous == cause else 1
            streaks[key] = (cause, count)
            if count >= MAX_CONSECUTIVE_FAILURES and key not in stopped_stages:
                stopped_stages.add(key)
                counters['stop_reasons'].append({'stage': stage, 'cause': cause,
                                                 'attempts': count, 'origin': str(origin or '')[:32]})
                run.record('候选早停', '未覆盖', '%s（%s）连续 %d 次同因失败，停止本来源候选；其它来源可继续，未测样本留待重测' %
                           (stage, origin or '全部分类', count))
                run.incomplete = True

        def recovered(stage, origin=''):
            streaks.pop((stage, str(origin or '')), None)

        def limit(name):
            if name not in counters['limits_reached']:
                counters['limits_reached'].append(name)

        def succeeded():
            return media_valid if playback else player_valid

        def category_stopped():
            return ('categoryContent', '') in stopped_stages

        def chain_stopped(origin):
            return any((stage, str(origin or '')) in stopped_stages
                       for stage in ('detailContent', 'playerContent', 'playback'))

        def explore(candidate_pools, detail_limit, reserve_search=False):
            nonlocal detail_valid, player_valid, media_valid, parser_seen, non_http_seen
            if not detail_available or run.timed_out or succeeded():
                return
            selected = _fair_samples(candidate_pools)
            for vod_id, origin in selected:
                if chain_stopped(origin):
                    continue
                if str(vod_id) in attempted_ids:
                    continue
                if counters['details_attempted'] >= detail_limit:
                    break
                attempted_ids.add(str(vod_id))
                counters['details_attempted'] += 1
                if origin not in counters['origins_attempted']:
                    counters['origins_attempted'].append(origin)
                detail = optional_call('detailContent', _detail, _origin=origin, vod_id=vod_id)
                if detail is _MISSING:
                    continue
                if not detail['list']:
                    run.record('详情候选', '空结果', origin + '真实 vod_id 返回空详情，继续其他真实样本')
                    failed('detailContent', '空结果', 'empty detail list', origin)
                    continue
                detail_valid = True
                result['coverage']['detailContent'] = True
                row_samples = [_play_samples(row) for row in detail['list']]
                if not any(row_samples):
                    run.record('详情候选', '无播放线路', origin + '真实详情有效，但没有播放线路/剧集')
                    failed('detailContent', '无播放线路', 'detail without playable samples', origin)
                    continue
                recovered('detailContent', origin)
                if not player_available:
                    continue
                # One row with many episodes cannot consume the entire source budget.
                video_attempts = 0
                video_candidates = [row[i] for i in range(MAX_LINES_PER_VIDEO * MAX_EPISODES_PER_LINE)
                                    for row in row_samples if i < len(row)]
                seen_episodes = set()
                for flag, play_id in video_candidates:
                    if chain_stopped(origin):
                        break
                    episode_key = (flag, play_id)
                    if episode_key in seen_episodes:
                        continue
                    seen_episodes.add(episode_key)
                    if counters['players_attempted'] >= MAX_PLAYER_CANDIDATES:
                        limit('playerContent')
                        return
                    if reserve_search and counters['players_attempted'] >= MAX_PLAYER_CANDIDATES - MAX_PLAYER_PER_VIDEO:
                        limit('搜索预留预算')
                        return
                    if video_attempts >= MAX_PLAYER_PER_VIDEO:
                        limit('单影片播放候选')
                        break
                    video_attempts += 1
                    counters['players_attempted'] += 1
                    candidate = optional_call('playerContent', _player, _origin=origin, flag=flag, play_id=play_id)
                    if candidate is _MISSING:
                        continue
                    player_valid = True
                    recovered('playerContent', origin)
                    result['coverage']['playerContent'] = True
                    run.record('样本串联', '通过', origin + '真实 vod_id → detail → $$$线路/#剧集 → player')
                    if not playback:
                        return
                    if str(candidate['parse']) != '0' or str(candidate.get('jx', 0)) != '0':
                        parser_seen = True
                        run.record('playback', '未覆盖', '当前候选需要宿主解析器；继续其他真实线路/影片')
                        continue
                    if urllib.parse.urlsplit(candidate['url']).scheme not in ('http', 'https'):
                        non_http_seen = True
                        run.record('playback', '未覆盖', '当前候选为非 HTTP(S) 协议；继续其他真实线路/影片')
                        continue
                    probe_key = (candidate['url'], tuple(sorted(candidate['header'].items())))
                    if probe_key in probed_urls:
                        continue
                    if counters['media_attempted'] >= MAX_MEDIA_CANDIDATES or counters['media_bytes'] >= MAX_STREAM:
                        limit('媒体响应')
                        return
                    probe_ceiling = MAX_STREAM - MAX_PROBE_READ if reserve_search else MAX_STREAM
                    if reserve_search and (counters['media_attempted'] >= MAX_MEDIA_CANDIDATES - 1
                                           or counters['media_bytes'] >= probe_ceiling):
                        limit('搜索预留预算')
                        return
                    probed_urls.add(probe_key)
                    counters['media_attempted'] += 1
                    before = len(run.optional_errors)
                    probe = run.attempt('playback', lambda: _stream_probe(
                        candidate, timeout, min(MAX_PROBE_READ, probe_ceiling - counters['media_bytes']),
                        counters, result.get('deep_media_requested', False)), optional=True)
                    recent = run.optional_errors[before:]
                    failures['playback'].extend(recent)
                    if probe is _MISSING:
                        if recent:
                            failed('playback', recent[-1][0], recent[-1][1], origin)
                        if counters['media_bytes'] >= MAX_STREAM or counters['media_attempted'] >= MAX_MEDIA_CANDIDATES:
                            limit('媒体响应')
                        run.record('媒体候选', '警告', '当前线路媒体响应未通过；继续其它真实线路/影片')
                        continue
                    recovered('playback', origin)
                    result['coverage']['playback'] = True
                    media_valid = True
                    result['media_evidence'] = {'origin': origin, 'line': flag[:80], 'detail': probe}
                    probe_record = counters.get('http_probes', [])[-1] if counters.get('http_probes') else {}
                    if probe_record.get('hls_segment_requested'):
                        counters['hls_segments_requested'] = True
                    if result.get('deep_media_requested'):
                        candidate_size = len(candidate['url'].encode('utf-8')) + sum(
                            len(str(k).encode('utf-8')) + len(str(v).encode('utf-8'))
                            for k, v in candidate['header'].items())
                        if len(candidate['url']) <= 8192 and candidate_size <= 16 * 1024:
                            result['_media_decode_candidate'] = {
                                'url': candidate['url'], 'header': candidate['header']}
                        else:
                            result['_media_decode_candidate_omitted'] = 'candidate_size_limit'
                    run.record('流响应证据', '通过', probe)
                    return
                if succeeded():
                    return

        home = _MISSING
        if available('homeContent'):
            home = call('homeContent', lambda value: _listing(value, True))
            if home is not _MISSING:
                collect(home, '首页')
                if not home.get('class') and not home.get('list'):
                    run.empty('homeContent', '首页分类与推荐均为空；没有真实首页数据')
        if mode == 'quick':
            for method in ('homeVideoContent', 'categoryContent', 'searchContent', 'detailContent', 'playerContent', 'playback'):
                run.skip(method, 'quick：未执行此阶段', False)
            result['optional_checks']['searchContent'] = {
                'status': '未验证', 'reason': 'quick 模式不执行搜索接口'}
            return result
        if available('homeVideoContent', False):
            videos = call('homeVideoContent', _listing)
            if videos is not _MISSING:
                collect(videos, '首页推荐')
                if not videos['list']:
                    run.empty('homeVideoContent', '首页推荐为空，内容未覆盖', False)
        player_available = available('playerContent', False)
        detail_available = available('detailContent', False)
        query = keyword.strip() if isinstance(keyword, str) else ''
        browse_limit = MAX_DETAIL_SAMPLES - 2 if query else MAX_DETAIL_SAMPLES
        categories = home.get('class', [])[:MAX_CATEGORY_SAMPLES] if home is not _MISSING else []
        category_available = available('categoryContent', False)
        # A real later category gets a slot before leftover home rows. Search keeps
        # two details, four player calls, and one 16 KiB media response in reserve.
        warmup_limit = min(MAX_HOME_WARMUP_DETAILS, max(0, browse_limit - len(categories)))
        explore(pools, warmup_limit, reserve_search=bool(query))
        category_valid = False
        if not category_available:
            result['optional_checks']['categoryContent'] = {
                'status': '未覆盖', 'reason': '源未实现分类接口；首页或搜索仍可独立串联真实影片'}
        elif category_available:
            if succeeded():
                reason = '已有媒体证据，未追加分类抽样' if media_valid else '已有播放接口证据，未追加分类抽样'
                run.skip('categoryContent', reason, False)
                result['optional_checks']['categoryContent'] = {'status': '未验证', 'reason': reason}
            elif not categories:
                run.skip('categoryContent', '没有真实分类 ID；未使用伪造 ID', False)
            else:
                for index, item in enumerate(categories):
                    if succeeded() or category_stopped():
                        break
                    counters['categories_attempted'] += 1
                    category = optional_call('categoryContent', _listing, tid=item['type_id'])
                    if category is _MISSING:
                        continue
                    if category['list']:
                        recovered('categoryContent')
                        category_valid = True
                        origin = '分类' if index == 0 else '分类%d' % (index + 1)
                        collect(category, origin)
                        # Do not wait on the next category before using these real IDs.
                        explore([(origin, category['list'])],
                                min(browse_limit, counters['details_attempted'] + 1),
                                reserve_search=bool(query))
                    else:
                        failed('categoryContent', '空结果', 'empty category list')
                        run.record('分类候选', '空结果', '真实分类返回空 list，继续下一个分类')
        result['coverage']['categoryContent'] = category_valid
        explore(pools, browse_limit, reserve_search=bool(query))
        if available('searchContent', False):
            if not query:
                run.skip('searchContent', '未提供站点专属搜索词；跳过搜索，其余真实接口独立验证', False)
                result['optional_checks']['searchContent'] = {
                    'status': '未验证', 'reason': '未提供站点专属搜索词'}
            else:
                option = {'keyword': query[:4000], 'origin': '用户输入', 'field': 'keyword'}
                candidate = dict(option, attempted=True, matched=False)
                candidate['keyword'] = option['keyword'][:160]
                result['search_candidates'].append(candidate)
                run.record('搜索候选', '通过', '仅使用用户提供的站点专属搜索词：' + candidate['keyword'])
                search = call('searchContent', _listing, optional=True, keyword=option['keyword'])
                if search is _MISSING:
                    timed_out = any(row.get('stage') == 'searchContent' and row.get('category') == '超时'
                                    for row in result['diagnostics'])
                    state = '超时' if timed_out else '异常'
                    candidate['status'] = state
                    result['optional_checks']['searchContent'] = {'status': state, 'reason': '搜索异常单独记录'}
                elif search['list']:
                    candidate.update(matched=True, status='命中')
                    result['optional_checks']['searchContent'] = {'status': '通过', 'reason': '站点专属词返回真实影片'}
                    # Search hits are real data and can repair a search-only source's chain.
                    explore([('搜索', search['list'])], MAX_DETAIL_SAMPLES)
                else:
                    result['coverage']['searchContent'] = False
                    candidate['status'] = '空结果'
                    result['optional_checks']['searchContent'] = {'status': '警告', 'reason': '专属词未命中；不影响其它链路'}
                    run.record('searchContent', '警告', '站点专属词无命中，搜索单独记录，不自动替换词')
        else:
            result['optional_checks']['searchContent'] = {'status': '未覆盖', 'reason': '源未实现搜索接口'}
        # If search did not produce a working chain, use the remaining browse budget.
        explore(pools, MAX_DETAIL_SAMPLES)
        result['coverage']['detailContent'] = detail_valid
        result['coverage']['playerContent'] = player_valid
        result['parser_required_seen'] = parser_seen
        result['non_http_seen'] = non_http_seen
        if not category_valid and failures['categoryContent']:
            run.errors.append(failures['categoryContent'][0])
        if not detail_valid:
            if failures['detailContent']:
                run.errors.append(failures['detailContent'][0])
                run.record('detailContent', '失效', failures['detailContent'][0][1], category=failures['detailContent'][0][0])
            else:
                run.skip('detailContent', '真实首页/分类/搜索样本未取得非空详情；未伪造 ID')
        if not player_valid:
            if failures['playerContent']:
                run.errors.append(failures['playerContent'][0])
                run.record('playerContent', '失效', failures['playerContent'][0][1], category=failures['playerContent'][0][0])
            else:
                run.skip('playerContent', '真实详情中未取得可验证的播放接口结果')
        if playback and not media_valid:
            if failures['playback']:
                run.errors.append(failures['playback'][0])
            else:
                run.skip('playback', '媒体响应未覆盖；可能需要解析器/其它协议，或没有可探测的真实播放地址')
        elif not playback:
            run.skip('playback', '选项未启用；仅检查播放接口，不代表可播，未验证解码', False)
        remaining = [item for item in _fair_samples(pools) if str(item[0]) not in attempted_ids]
        if remaining and not succeeded() and counters['details_attempted'] >= MAX_DETAIL_SAMPLES:
            limit('detailContent')
            run.record('详情候选', '未覆盖', '单源详情探测上限为 %d 个真实 ID；另有 %d 个样本留待重测' %
                       (MAX_DETAIL_SAMPLES, len(remaining)))
            run.incomplete = True
        if 'playerContent' in counters['limits_reached'] and not succeeded():
            run.record('player候选', '未覆盖', '单源 playerContent 探测上限为 %d 次；达到上限后停止继续调用' % MAX_PLAYER_CANDIDATES)
            run.incomplete = True
        for stage in ('categoryContent', 'detailContent', 'playerContent', 'playback'):
            if result['coverage'].get(stage):
                for diagnostic in result['diagnostics']:
                    if diagnostic.get('stage') == stage:
                        diagnostic['recovered'] = True
                        diagnostic['recovery'] = '其它真实候选已验证成功；此前异常仍保留供排查'
                for check in result['checks']:
                    if check.get('stage') == stage and check.get('status') == '失效':
                        check['status'] = '已恢复'
    except _StepTimeout:
        for method in CORE:
            if not result['coverage'][method] and not any(c['stage'] == method for c in result['checks']):
                run.skip(method, '前序阶段超时；未再调用源代码')
    except BaseException as exc:
        category, message = _classify(exc)
        run.errors.append((category, message))
    finally:
        if not run.timed_out:
            if obj is not None and methods.get('destroy', (False,))[0]:
                try:
                    run.attempt('destroy', lambda: _call(obj, 'destroy'))
                except _StepTimeout:
                    pass
            if not run.timed_out:
                sys.path[:] = old_path
                sys.modules.pop(module_name, None)
                for key, value in saved_base.items():
                    if value is _MISSING:
                        sys.modules.pop(key, None)
                    else:
                        sys.modules[key] = value
        result['elapsed_ms'] = int((time.monotonic() - started) * 1000)
        result['logs'] = run.log.text()
        result['logs_truncated'] = run.log.truncated
        if not run.timed_out:
            socket.setdefaulttimeout(previous_socket_timeout)
        result['worker_cleanup_required'] = run.timed_out
        result['evidence'] = ('实际导入/实例化和已列明的接口调用；每阶段有独立截止时间。'
                              '只使用真实分类/影片/播放 ID；未请求无关站点。'
                              + ('深度模式最多请求一个HLS首分片，附加读取总量不超过 32 KiB；' if result.get('deep_media_requested') else '基础模式不请求 HLS 分片。')
                              + 'Android MediaPlayer解码冒烟由宿主单独执行，不代表整片播放。'
                              + ('使用 base.spider 最小模拟，模拟方法不计覆盖。' if shim else '')
                              + ('超时 daemon 保留至一次性 worker 进程清理，禁止复用该进程。' if run.timed_out else ''))
        if mode == 'static' or result['category'] == '非Spider源':
            result['evidence'] = '仅读取和编译源文本；未导入源，动态接口全部未覆盖。'
        if result['category'] not in ('静态检查', '非Spider源'):
            _finish(result, run, started, mode, shim)
        _next_action(result)
    return result


def _finish(result, run, started, mode, shim):
    if run.errors:
        priority = ('超时', '缺依赖', 'base_compatibility', '媒体访问受限', '需配置/登录', '网络异常', '代码异常', '接口异常')
        category = next((c for c in priority if any(e[0] == c for e in run.errors)), '运行异常')
        status = ('环境异常' if category == 'base_compatibility' else
                  '部分' if any(result['coverage'].values()) else '失效')
        result.update(status=status, category=category,
                      detail='；'.join(e[1] for e in run.errors[:4])[:1600])
    else:
        required = ('init', 'homeContent') if mode == 'quick' else FULL_REQUIRED
        covered = all(result['coverage'].get(key) for key in required)
        if covered and not run.incomplete:
            result.update(status='快速通过' if mode == 'quick' else '通过',
                          category='快速检查' if mode == 'quick' else '运行通过',
                          detail=('quick：初始化/首页已验证，分类/搜索/详情/播放未覆盖；名称接口为独立元数据' if mode == 'quick'
                                  else '真实影片链路通过：可用首页/分类/搜索样本 → detailContent → playerContent；searchContent 单独验证；未验证视频解码'))
        else:
            missing = [key for key in required if not result['coverage'].get(key)]
            result.update(status='部分', category='接口未覆盖',
                          detail='动态检查未完整覆盖：' + (', '.join(missing) or '存在空数据/未覆盖阶段'))
    result['elapsed_ms'] = int((time.monotonic() - started) * 1000)
    return result


def _next_action(result):
    category = result.get('category', '')
    actions = [row.get('next_action', '') for row in result.get('diagnostics', [])
               if row.get('stage') != 'searchContent' and row.get('category') == category and row.get('next_action')]
    if not actions:
        actions = [{
            '超时': '核对超时阶段的网络或源代码；可调整每步超时后重试，宿主须清理本次 worker。',
            '需配置/登录': '按源说明核对 extend、账号、Cookie 或 Token 配置后重试。',
            '网络异常': '核对源站连通性、响应状态与当前网络后重试。',
            'base_compatibility': ('核对源是否把 base.spider.Spider 当作父类；四壳基类构造仅接受 self，'
                                   'extend 应由 init(extend) 处理，并随源导入实际配套模块。'),
            '代码异常': '按失败阶段与异常类型修正源代码。',
            '接口异常': '按失败阶段修正返回结构：分类须有 type_id，影片须有真实 vod_id，播放须有非空有效 URL；展示名称和分页统计作为兼容提示。',
            '缺依赖': '请随源导入配套模块；第三方依赖须随固定运行时重新打包。',
            '接口未覆盖': ('检查未覆盖的详情/播放必要阶段；searchContent 仅在提供站点专属词时单独验证，分类用于补充影片样本。'
                              if result.get('search_candidates') else
                              '查看详情/播放阶段的真实样本覆盖；分类可补充影片，searchContent 可填写站点确认可命中的专属词。'),
            '非Spider源': '请选择包含顶层 class Spider 的入口文件，并一同导入配套模块。',
            '静态检查': '选择 quick 或 full 执行动态检查；full 以真实列表样本串联详情和播放，分类与搜索可扩展覆盖。',
            '快速检查': '选择 full 验证真实影片→详情→播放链路；分类用于扩展样本，searchContent 可填站点专属词。',
            '运行通过': '接口调用已通过；可开启流响应探测，实际视频解码仍需播放器验证。'
        }.get(category, '查看阶段证据与诊断信息后重试。')]
    result['next_action'] = '；'.join(dict.fromkeys(actions))[:1200]
    if not result.get('diagnostics') and category not in ('运行通过', '快速检查', '静态检查'):
        _diagnose(result, '汇总', category, result.get('detail', ''), result['next_action'])
    _assessment(result)
    return result


def _assessment(result):
    coverage = result.get('coverage', {})
    proven = [key for key in CONTENT_CORE + ('homeVideoContent', 'playback') if coverage.get(key)]
    required = ('init', 'homeContent') if result.get('mode') == 'quick' else FULL_REQUIRED
    missing = [key for key in required if not coverage.get(key)]
    category = result.get('category', '')
    content_errors = [row for row in result.get('diagnostics', [])
                      if row.get('stage') in CONTENT_CORE + ('homeVideoContent', 'playback')
                      and row.get('stage') != 'searchContent'
                      and not row.get('recovered')
                      and row.get('category') not in ('检测覆盖', '元数据警告')]
    if result.get('mode') == 'static':
        message = '静态检查已完成；内容运行能力尚未验证'
    elif coverage.get('playerContent'):
        message = '播放接口已通过'
    elif coverage.get('detailContent'):
        message = '详情接口已通过'
    elif any(coverage.get(key) for key in CONTENT_CORE):
        message = '内容接口已有通过项'
    else:
        message = '尚无已验证的内容接口'
    if result.get('mode') != 'static':
        if content_errors:
            message += '，另有接口异常或超时，查看失败阶段'
        elif missing:
            message += '，仍有未覆盖项；未覆盖不等于源失效'
        elif result.get('status') in ('通过', '快速通过'):
            message += '，所选模式的必要接口已覆盖'
        elif category not in ('运行通过', '快速检查'):
            message += '，另有运行告警'
    metadata_warning = not coverage.get('getName', False)
    if metadata_warning and result.get('mode') != 'static':
        message += '；getName 元数据未覆盖'
    failures = [row for row in result.get('diagnostics', [])
               if row.get('stage') != 'searchContent'
               and not row.get('recovered')
               and row.get('category') not in ('检测覆盖', '元数据警告')]
    failure = next((row for row in failures if row.get('category') == category),
                   failures[0] if failures else None)
    if failure and category not in ('运行通过', '快速检查', '静态检查', '接口未覆盖', '非Spider源'):
        result['first_failure'] = {key: str(failure.get(key, ''))[:240]
                                   for key in ('stage', 'category', 'message')}
        message += '；失败阶段 %s · %s：%s' % (
            failure.get('stage', '未知'), category, failure.get('message', ''))
    result['availability'] = ('流响应通过' if coverage.get('playback') else '播放接口通过' if coverage.get('playerContent') else '待验证播放')
    if category == '接口未覆盖' and coverage.get('playerContent'):
        message = '播放接口已通过；仍有未覆盖项；未覆盖不等于源失效：' + ', '.join(missing)
    optional_search = result.get('optional_checks', {}).get('searchContent', {})
    optional_search_status = optional_search.get('status', '')
    if optional_search_status in ('未验证', '未覆盖'):
        message += '；searchContent 单独标记为%s' % optional_search_status
    elif optional_search_status in ('警告', '异常', '超时'):
        message += '；searchContent 单独验证：%s' % optional_search_status
    result['assessment'] = message[:480]
    result['summary'] = message[:480]
    result['verification_scope'] = {
        'dynamic_interfaces_executed': any(
            row.get('stage') in CORE + ('homeVideoContent', 'playback')
            and row.get('status') in ('通过', '失效', '超时', '警告')
            for row in result.get('checks', [])),
        'media_http_response_verified': bool(coverage.get('playback')),
        'media_decoding_verified': False,
        'hls_segments_requested': bool(result.get('sampling', {}).get('hls_segments_requested', False)),
        'hls_segment_http_verified': any(row.get('hls_segment_valid') for row in result.get('sampling', {}).get('http_probes', []))}
    result['capabilities'] = proven
    result['uncovered_required'] = missing if result.get('mode') != 'static' else list(required)
    result['metadata_warnings'] = ['getName'] if metadata_warning else []
    _usability(result)
    if missing and result.get('mode') != 'static':
        _diagnose(result, '能力评估', '检测覆盖', message,
                  '已通过能力：' + (', '.join(proven) or '暂无') + '；待验证：' + ', '.join(missing))
    return result


def _usability(result):
    """Interpret actual failures before generic sample limits; never infer decoding."""
    coverage = result.get('coverage', {})
    sampling = result.get('sampling', {})
    diagnostics = [row for row in result.get('diagnostics', [])
                   if row.get('stage') not in ('searchContent', 'getName', '能力评估')
                   and row.get('category') not in ('检测覆盖', '元数据警告', '兼容提醒', '接口未覆盖')]
    def http_code(row, code):
        return bool(re.search(r'HTTP(?: Error)?\s*' + str(code) + r'\b', row.get('message', ''), re.I))
    media_forbidden = any(row.get('stage') == 'playback' and http_code(row, 403) for row in diagnostics)
    config_rows = [row for row in diagnostics if row.get('category') == '需配置/登录'
                   and not (row.get('stage') == 'playback' and http_code(row, 403))]
    categories = {row.get('category') for row in diagnostics}
    partial = [key for key in ('init', 'homeContent') if not coverage.get(key)]
    for row in diagnostics:
        stage = row.get('stage', '')
        if stage and stage not in partial:
            partial.append(stage)
    if any(row.get('stage') == '分类候选' and row.get('status') == '空结果'
           for row in result.get('checks', [])):
        partial.append('分类空结果')
    if any(row.get('stage') == 'categoryContent' and '源未实现此接口' in row.get('detail', '')
           for row in result.get('checks', [])):
        partial.append('categoryContent')
    state, reason, code = '待验证', '', 'no_real_samples'
    if coverage.get('playback'):
        state = '部分可用' if partial else '可用'
        level = 'media_http'
        hls = 'HLS 清单' in result.get('media_evidence', {}).get('detail', '')
        reason = ('已找到真实影片→详情→播放链路，HLS 清单 HTTP 响应正常；分片与视频解码未验证'
                  if hls else '已找到真实影片→详情→播放链路，媒体 HTTP 响应正常；视频解码未验证')
        code = 'media_http_partial' if partial else 'media_http_verified'
        if partial:
            reason += '；其它已测异常或缺失项：' + '、'.join(partial[:6])
    else:
        level = ('player_interface' if coverage.get('playerContent') else
                 'detail_interface' if coverage.get('detailContent') else
                 'listing' if any(coverage.get(key) for key in ('homeContent', 'categoryContent', 'searchContent', 'homeVideoContent')) else
                 'static' if result.get('mode') == 'static' else 'none')
        base_simulated = bool(result.get('base_shim_used')) or any(row.get('stage') == 'base兼容' and row.get('status') == '模拟'
                             for row in result.get('checks', []))
        base_error = result.get('category') == 'base_compatibility' or any(
            row.get('stage') == '模块加载' and (
                row.get('category') == 'base_compatibility' or
                (base_simulated and ('object.__init__()' in row.get('message', '') or
                                     'takes no arguments' in row.get('message', ''))))
            for row in diagnostics)
        repeats = [row for row in sampling.get('stop_reasons', [])
                   if row.get('attempts', 0) >= 3]
        empty_category_repeats = [row for row in repeats
                                  if row.get('stage') == 'categoryContent'
                                  and str(row.get('cause', '')).startswith('空结果:')]
        repeats = [row for row in repeats if row not in empty_category_repeats]
        if base_error:
            state, code, reason = '环境异常', 'base_compatibility', '源加载遇到四壳基类构造契约不匹配；核对源配套 base 与目标壳环境，尚未据此判定站点失效'
        elif result.get('category') in ('检测器异常', '运行环境'):
            state, code, reason = '环境异常', 'environment_error', '检测器或宿主运行异常，查看诊断后复测；不据此判定源站失效'
        elif config_rows or (result.get('category') == '需配置/登录' and not media_forbidden):
            state, code, reason = '需配置', 'config_required', '检测遇到明确登录/配置限制，核对账号、Cookie、Token 或 extend 后复测'
        elif '缺依赖' in categories or result.get('category') == '缺依赖':
            state, code, reason = '环境异常', 'environment_error', '运行环境缺少源所需模块；补齐配套模块或 APK 依赖后复测'
        elif '超时' in categories or result.get('category') == '超时':
            state, code, reason = '环境异常', 'timeout', '检测在已标明阶段超时；本次未证明源失效，需核对网络或稍后复测'
        elif media_forbidden:
            state, code, reason = '环境异常', 'access_restricted', '已取得播放地址，但媒体 HTTP 403 访问受限；核对 Referer、请求头、地址时效或服务端访问规则，先依据响应证据排查'
        elif any(row.get('stage') == 'playback' and
                 (http_code(row, 404) or http_code(row, 410)) for row in diagnostics):
            state, code, reason = '疑似失效', 'media_address_gone', '已测播放地址返回 HTTP 404/410，当前地址疑似失效；这不证明其它影片或线路均失效'
        elif any(row.get('category') == '网络异常' and
                 not any(http_code(row, status) for status in (404, 410)) for row in diagnostics):
            state, code, reason = '环境异常', 'network_error', '源站或媒体请求失败；查看 HTTP 状态、连接和请求参数后复测，尚未证明整源失效'
        elif any(row.get('stage') in ('语法', '模块加载') and row.get('category') in ('代码异常', '接口异常')
                 for row in diagnostics):
            state, code, reason = '疑似失效', 'load_error', '源文件语法或加载错误，本环境未启动源；查看异常，不将加载失败直接解释为站点停用'
        elif result.get('mode') == 'static':
            code, reason = 'static_only', '仅静态检查；尚未执行源接口或验证播放'
        elif result.get('mode') == 'quick':
            code, reason = 'quick_only', '快速模式仅执行初始化/首页；详情、播放与媒体响应尚未验证'
        elif coverage.get('playerContent') and not result.get('playback_requested', False):
            code, reason = 'media_probe_disabled', '播放接口已返回有效地址；未启用媒体响应探测，实际可播性尚未验证'
        elif result.get('parser_required_seen'):
            code, reason = 'parser_required', '已取得播放指令，需要宿主解析器；本检测器未执行该解析器，需在对应播放器验证'
        elif result.get('non_http_seen'):
            code, reason = 'non_http_protocol', '已取得非 HTTP(S) 播放指令，需在支持该协议的播放器验证'
        elif sampling.get('limits_reached') or sampling.get('media_bytes', 0) >= MAX_STREAM:
            code, reason = 'sample_budget_exhausted', '本次抽样预算已用完，尚未取得可用媒体响应；查看已测阶段和失败证据，未覆盖不等于失效'
        elif empty_category_repeats and not repeats:
            code, reason = 'no_category_results', '已尝试 %d 个真实分类但列表均为空；本轮未取得可验证媒体的影片链路，搜索型或动态目录源仍待验证' % empty_category_repeats[0].get('attempts', 0)
        elif repeats:
            stopped = repeats[0]
            stage = stopped.get('stage', '')
            code = {'playerContent': 'player_repeated_failure', 'detailContent': 'detail_repeated_failure',
                    'playback': 'media_repeated_failure', 'categoryContent': 'category_repeated_failure'}.get(stage, 'repeated_failure')
            state = '疑似失效'
            reason = '%s 在 %d 次连续真实候选尝试中出现同型失败，已停止无收益重复；当前抽样疑似不可用，保留未测候选，建议复测确认' % (stage, stopped.get('attempts', 3))
        elif any(row.get('stage') == '详情候选' and row.get('status') == '无播放线路'
                 for row in result.get('checks', [])):
            code, reason = 'no_playable_episodes', '已取得真实详情，但已测详情没有有效播放线路/剧集；可能是目录或非视频内容，尚未验证可播'
        elif sampling.get('details_attempted', 0) and not coverage.get('detailContent') and not diagnostics:
            code, reason = 'detail_empty', '已尝试真实影片 ID，返回详情为空；尚未取得可验证播放链路，保留其它候选供复测'
        elif ((sampling.get('details_attempted', 0) >= 3 or sampling.get('players_attempted', 0) >= 3)
              and diagnostics):
            state, code, reason = '疑似失效', 'repeated_failure', '多个真实影片/线路候选失败，当前抽样疑似不可用；查看实际失败阶段，未测候选仍保留'
        elif sampling.get('limits_reached'):
            code, reason = 'sample_budget_exhausted', '本次抽样预算已用完，尚未取得可用媒体响应；查看已测阶段和失败证据，未覆盖不等于失效'
        elif sampling.get('details_attempted', 0):
            code, reason = 'detail_empty', '已尝试真实影片，尚未取得有效播放链路；查看详情和播放阶段'
        else:
            code, reason = 'no_real_samples', '首页/分类未取得可串联的真实影片样本；搜索型源可填站点专属词后重测'
        if sampling and result.get('mode') == 'full':
            reason += '；已测详情 %d、播放 %d、媒体 %d 次' % (
                sampling.get('details_attempted', 0), sampling.get('players_attempted', 0), sampling.get('media_attempted', 0))
    result['usability'] = {
        'state': state, 'reason': reason[:640], 'reason_code': code, 'evidence_level': level,
        'partial_features': partial if coverage.get('playback') else [],
        'media_http_verified': bool(coverage.get('playback')), 'media_decoding_verified': False,
        'sampled_not_exhaustive': True}
    result['verification_scope']['sampled_not_exhaustive'] = True
    result['verification_scope']['hls_segments_requested'] = bool(
        sampling.get('hls_segments_requested', False))
    result['verification_scope']['media_bytes_read'] = sampling.get('media_bytes', 0)
    if coverage.get('playback'):
        result['next_action'] = '已取得媒体 HTTP 响应证据；如需确认实际播放，请在目标播放器验证 HLS 分片、解析器及视频解码。'
    elif code == 'access_restricted':
        result['next_action'] = '优先核对源返回的 Referer/User-Agent 等请求头、播放地址时效和防盗链，再检查鉴权；不要仅凭媒体 403 判断缺账号。'
    elif code == 'base_compatibility':
        result['next_action'] = ('四壳 base.spider.Spider.__init__() 仅接受 self；将 extend 写入 init(extend)，'
                                 '并随源导入实际配套模块。')
    elif code == 'no_category_results':
        result['next_action'] = '本轮抽样分类均无影片，尚未取得媒体验证证据；若源依赖搜索，请填站点专属词后重新检测，并核对已测详情/播放记录。'
    elif code.endswith('repeated_failure') or code == 'repeated_failure':
        failure = result.get('first_failure', {}).get('message', '')
        result['next_action'] = ('查看连续失败阶段及返回结构%s；三次同因后已停止重复，可用其它真实样本或稍后复测。' %
                                 ('（' + failure[:180] + '）' if failure else ''))
    return result


def _encode(result):
    output = json.dumps(result, ensure_ascii=False)
    if len(output.encode('utf-8')) > 96 * 1024:
        result['logs'] = result.get('logs', '')[:1024]
        result['logs_truncated'] = True
        for check in result.get('checks', []):
            check['detail'] = check['detail'][:160]
        for diagnostic in result.get('diagnostics', []):
            diagnostic['message'] = diagnostic.get('message', '')[:160]
            diagnostic['next_action'] = diagnostic.get('next_action', '')[:240]
        output = json.dumps(result, ensure_ascii=False)
    return output


def runtime_selftest():
    """Validate fixed APK dependencies before any imported source is executed.

    The Java host must pause the batch when ok is false. No network or source
    files are touched. This probes native AES code, not just package presence.
    """
    began = time.monotonic()
    result = {'ok': False, 'category': '运行环境', 'checker_version': CHECKER_VERSION,
              'checks': [], 'diagnostics': [], 'next_action': '',
              'worker_cleanup_required': False}
    log = _BoundedLog()
    stage = 'requests'
    try:
        def check_requests():
            module = importlib.import_module('requests')
            if not callable(getattr(module, 'Session', None)) or not callable(getattr(module, 'get', None)):
                raise RuntimeError('requests 导入成功但缺少 Session/get，固定依赖被覆盖或不完整')
            return str(getattr(module, '__version__', 'unknown'))[:80]
        version = _timed(check_requests, 15, log)
        result['checks'].append({'stage': 'requests', 'status': '通过', 'version': version})
        stage = 'Crypto.Cipher.AES'
        def check_aes():
            aes = importlib.import_module('Crypto.Cipher.AES')
            key = bytes.fromhex('000102030405060708090a0b0c0d0e0f')
            plaintext = bytes.fromhex('00112233445566778899aabbccddeeff')
            expected = bytes.fromhex('69c4e0d86a7b0430d8cdb78070b4c55a')
            encrypted = aes.new(key, aes.MODE_ECB).encrypt(plaintext)
            if encrypted != expected:
                raise RuntimeError('AES-128 ECB 已知向量加密校验失败')
            if aes.new(key, aes.MODE_ECB).decrypt(expected) != plaintext:
                raise RuntimeError('AES-128 ECB 已知向量解密校验失败')
            return encrypted.hex()
        ciphertext = _timed(check_aes, 15, log)
        result['checks'].append({'stage': stage, 'status': '通过',
                                 'vector': 'AES-128 ECB', 'ciphertext': ciphertext})
        result.update(ok=True, detail='固定 requests 与 Crypto AES 原生运算自检通过',
                      next_action='环境自检通过，可开始逐源检测。')
    except BaseException as exc:
        category, message = _classify(exc)
        dependency = _dependency_info(exc)
        action = ('暂停整批源检测；修复 APK 固定依赖与原生库加载后重试。'
                  + (dependency['next_action'] if dependency else
                     '请核对 Android ABI、CPython 版本及依赖完整性，避免将环境错误判为源代码异常。'))
        result.update(detail=stage + ' 自检失败：' + message[:1200], next_action=action[:1200],
                      worker_cleanup_required=isinstance(exc, _StepTimeout))
        result['checks'].append({'stage': stage, 'status': '失效', 'detail': message[:480]})
        _diagnose(result, stage, '运行环境', message, action, dependency)
        result['cause_category'] = category
    result['elapsed_ms'] = int((time.monotonic() - began) * 1000)
    result['logs'] = log.text()
    result['logs_truncated'] = log.truncated
    return json.dumps(result, ensure_ascii=False)


def run_file(path, name='', extend='', keyword='', mode='full', timeout=30, playback=True, deep_media=False):
    try:
        return _encode(_run_file_impl(path, name, extend, keyword, mode, timeout, playback, deep_media))
    except BaseException as exc:
        category, message = _classify(exc)
        return _encode(_next_action({'name': str(name or os.path.basename(path))[:160], 'status': '错误',
                        'category': '检测器异常', 'detail': category + '：' + message,
                        'checks': [], 'elapsed_ms': 0, 'checker_version': CHECKER_VERSION,
                        'diagnostics': [], 'coverage': {}, 'mode': mode,
                        'worker_cleanup_required': True}))


def inspect_source(name, source, exercise=True):
    import tempfile
    if not isinstance(source, str) or len(source.encode('utf-8')) > MAX_SOURCE:
        return {'name': str(name)[:160], 'status': '失效', 'category': '接口异常',
                'detail': '源文本类型错误或超过 8 MiB', 'checks': [], 'elapsed_ms': 0}
    fd, path = tempfile.mkstemp(prefix='spidercheck-', suffix='.py')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            stream.write(source)
        return _run_file_impl(path, name or os.path.basename(path), '', '',
                              'full' if exercise else 'static', 30, False)
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def run_json(payload):
    try:
        if not isinstance(payload, str) or len(payload) > MAX_SOURCE:
            raise _SchemaError('批次输入过大或不是文本')
        entries = json.loads(payload)
        if not isinstance(entries, list) or len(entries) > 32:
            raise _SchemaError('批次必须是最多 32 项的数组')
        results = []
        for entry in entries:
            if not isinstance(entry, dict):
                raise _SchemaError('批次每项必须是 object')
            result = inspect_source(entry.get('name', 'source.py'), entry.get('text', ''),
                                    bool(entry.get('exercise', True)))
            results.append(result)
            if result.get('worker_cleanup_required'):
                break
        return json.dumps(results, ensure_ascii=False)
    except BaseException as exc:
        category, message = _classify(exc)
        return json.dumps([{'status': '错误', 'category': category, 'detail': message}], ensure_ascii=False)
