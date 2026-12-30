"""发 HTTP 请求，同一个服务的连接用完留着下次接着用。

urllib 每次请求都重新连接和握手，网络越慢越费时间。这里的 urlopen 用法和 urllib 的一样，
请求完把连接放回池子。系统配了代理、遇到跳转时，原样交给 urllib 处理。
"""
from __future__ import annotations

import http.client
import io
import select
import ssl
import threading
import time
import urllib.request
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit

# 连接闲置超过这么久就不再用。多数服务端一分钟内会关掉闲置连接，留得比它短。
IDLE_SECONDS = 20
# 每个服务最多留这么多条闲置连接。并发更多时照常新建，用完直接关。
PER_HOST = 4
PROXY_CHECK_SECONDS = 30
ERROR_BODY_BYTES = 64 * 1024
_REDIRECTS = (301, 302, 303, 307, 308)

_lock = threading.Lock()
_idle = {}
_context = None
_proxy_cache = (0.0, {})


def _plain(request, timeout):
    if timeout is None:
        return urllib.request.urlopen(request)
    return urllib.request.urlopen(request, timeout=timeout)


def _proxies():
    """系统当前的代理设置。读注册表要花时间，隔一会儿才重读。"""
    global _proxy_cache
    checked, found = _proxy_cache
    now = time.monotonic()
    if not checked or now - checked > PROXY_CHECK_SECONDS:
        try:
            found = urllib.request.getproxies()
        except Exception:
            found = {}
        _proxy_cache = (now, found)
    return found


def _proxied(scheme, host):
    if not _proxies().get(scheme):
        return False
    try:
        return not urllib.request.proxy_bypass(host)
    except Exception:
        return True


def _tls():
    global _context
    with _lock:
        if _context is None:
            _context = ssl.create_default_context()
        return _context


def _dropped(sock):
    """闲置期间对方关了连接，或者发来了不该有的数据。"""
    try:
        readable, _, _ = select.select([sock], [], [], 0)
    except (OSError, ValueError):
        return True
    return bool(readable)


def _take(key):
    """取一条还能用的闲置连接，没有就返回 None。"""
    while True:
        with _lock:
            parked = _idle.get(key)
            if not parked:
                return None
            connection, since = parked.pop()
        if (time.monotonic() - since <= IDLE_SECONDS and connection.sock is not None
                and not _dropped(connection.sock)):
            return connection
        connection.close()


def _park(key, connection):
    now = time.monotonic()
    with _lock:
        parked = _idle.setdefault(key, [])
        # 顺手清掉放过期的，免得闲置连接一直占着。
        expired = [row[0] for row in parked if now - row[1] > IDLE_SECONDS]
        parked[:] = [row for row in parked if now - row[1] <= IDLE_SECONDS]
        if len(parked) < PER_HOST:
            parked.append((connection, now))
        else:
            expired.append(connection)
    for old in expired:
        old.close()


def close_idle():
    """关掉全部闲置连接。"""
    with _lock:
        parked = [connection for rows in _idle.values() for connection, _ in rows]
        _idle.clear()
    for connection in parked:
        connection.close()


def _connect(scheme, host, port, timeout):
    options = {} if timeout is None else {"timeout": timeout}
    if scheme == "https":
        return http.client.HTTPSConnection(host, port, context=_tls(), **options)
    return http.client.HTTPConnection(host, port, **options)


class _Reply:
    """一次响应。读完后关闭时把连接放回池子，没读完就直接关连接。"""

    def __init__(self, key, connection, response):
        self._key, self._connection, self._response = key, connection, response
        self.status = self.code = response.status
        self.reason = response.reason
        self.headers = response.headers

    def read(self, amount=None):
        try:
            return self._response.read() if amount is None else self._response.read(amount)
        except http.client.HTTPException as error:
            raise URLError(error) from None

    def getheader(self, name, default=None):
        return self._response.getheader(name, default)

    def close(self):
        connection, self._connection = self._connection, None
        if connection is None:
            return
        finished = self._response.isclosed()
        self._response.close()
        if finished and connection.sock is not None:
            _park(self._key, connection)
        else:
            connection.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def _timed_out(error):
    return isinstance(error, TimeoutError) or isinstance(getattr(error, "reason", None), TimeoutError)


def _exchange(connection, request, timeout):
    headers = dict(request.header_items())
    if timeout is not None:
        connection.timeout = timeout
        if connection.sock is not None:
            connection.sock.settimeout(timeout)
    connection.request(request.get_method(), request.selector, body=request.data, headers=headers)
    return connection.getresponse()


def urlopen(request, timeout=None):
    """和 urllib.request.urlopen 一样发出 request。4xx、5xx 抛 HTTPError，连不上抛 URLError。"""
    parts = urlsplit(request.full_url)
    scheme, host = parts.scheme, parts.hostname
    if scheme not in ("http", "https") or not host or _proxied(scheme, host):
        return _plain(request, timeout)
    key = (scheme, host, parts.port)
    connection = _take(key)
    reused = connection is not None
    while True:
        if connection is None:
            connection = _connect(scheme, host, parts.port, timeout)
        try:
            response = _exchange(connection, request, timeout)
        except (OSError, http.client.HTTPException) as error:
            connection.close()
            # 留着的连接可能刚被对方关掉，请求还没被处理。换一条新连接再发一次。
            if reused and not _timed_out(error):
                connection, reused = None, False
                continue
            if isinstance(error, TimeoutError):
                raise
            raise URLError(error) from None
        break
    reply = _Reply(key, connection, response)
    if response.status in _REDIRECTS:
        reply.close()
        return _plain(request, timeout)
    if response.status >= 400:
        try:
            body = reply.read(ERROR_BODY_BYTES)
        except (OSError, URLError):
            body = b""
        reply.close()
        raise HTTPError(request.full_url, response.status, response.reason, response.headers, io.BytesIO(body))
    return reply
