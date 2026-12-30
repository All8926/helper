"""连接复用：用本机起的 HTTP 服务验证，不访问外网。断言只看服务端收到了几条连接、调用方拿到了什么。"""
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from urllib.request import Request

from wxbot_framework import transport
from wxbot_framework.llm import LLMError, post_json


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self):
        server = self.server
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        server.seen.append({"path": self.path, "body": body, "peer": self.client_address,
                            "headers": {name.lower(): value for name, value in self.headers.items()}})
        status, headers, payload = server.replies.pop(0) if server.replies else (200, {}, b'{"ok":true}')
        if status is None:
            # 收到请求后什么都不回就断开。
            self.close_connection = True
            return
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        if headers.get("Transfer-Encoding") == "chunked":
            self.end_headers()
            for part in (payload[:3], payload[3:]):
                self.wfile.write(b"%x\r\n%s\r\n" % (len(part), part))
            self.wfile.write(b"0\r\n\r\n")
        else:
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        if headers.get("Connection") == "close":
            self.close_connection = True

    def log_message(self, *_):
        pass


class TransportTests(unittest.TestCase):
    def setUp(self):
        transport.close_idle()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.server.seen, self.server.replies = [], []
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1/chat/completions"
        direct = patch("wxbot_framework.transport._proxied", return_value=False)
        direct.start()
        self.addCleanup(direct.stop)
        self.addCleanup(transport.close_idle)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def post(self, body=b"{}", timeout=5, **headers):
        request = Request(self.url, data=body, headers={"Content-Type": "application/json", **headers}, method="POST")
        with transport.urlopen(request, timeout=timeout) as response:
            return response.status, response.read()

    def connections(self):
        return len({row["peer"] for row in self.server.seen})

    def test_requests_to_one_service_share_a_connection(self):
        for index in range(3):
            self.assertEqual(self.post(json.dumps({"n": index}).encode()), (200, b'{"ok":true}'))
        self.assertEqual([json.loads(row["body"])["n"] for row in self.server.seen], [0, 1, 2])
        self.assertEqual(self.connections(), 1)
        self.assertEqual(self.server.seen[0]["path"], "/v1/chat/completions")
        self.assertEqual(self.server.seen[0]["headers"]["content-type"], "application/json")

    def test_chunked_replies_are_read_whole_and_the_connection_is_kept(self):
        self.server.replies.append((200, {"Transfer-Encoding": "chunked"}, b'{"reply":"chunked"}'))
        self.assertEqual(self.post(), (200, b'{"reply":"chunked"}'))
        self.post()
        self.assertEqual(self.connections(), 1)

    def test_a_connection_the_server_closed_is_replaced_without_an_error(self):
        self.server.replies.append((200, {"Connection": "close"}, b'{"n":1}'))
        self.assertEqual(self.post(), (200, b'{"n":1}'))
        self.assertEqual(self.post(), (200, b'{"ok":true}'))
        self.assertEqual(self.connections(), 2)

    def test_a_kept_connection_that_died_is_retried_on_a_new_one(self):
        self.post()
        kept = transport._idle[("http", "127.0.0.1", self.server.server_address[1])][0][0]
        # 留着的连接在发请求时才发现已经不能用。
        with patch.object(kept, "request", side_effect=ConnectionResetError("reset")), \
                patch("wxbot_framework.transport._dropped", return_value=False):
            self.assertEqual(self.post(), (200, b'{"ok":true}'))
        self.assertEqual(len(self.server.seen), 2)
        self.assertEqual(self.connections(), 2)

    def test_a_new_connection_that_fails_is_reported(self):
        self.server.replies.append((None, {}, b""))
        with self.assertRaises(URLError):
            self.post()
        self.assertEqual(len(self.server.seen), 1)
        self.server.shutdown()
        self.server.server_close()
        transport.close_idle()
        with self.assertRaises(URLError):
            self.post()

    def test_a_slow_reply_times_out_and_is_not_sent_twice(self):
        self.post()
        release = threading.Event()
        self.addCleanup(release.set)
        original = Handler.do_POST

        def slow(handler):
            handler.server.seen.append({"peer": handler.client_address, "body": b"", "path": handler.path, "headers": {}})
            release.wait(5)

        with patch.object(Handler, "do_POST", slow):
            with self.assertRaises((TimeoutError, URLError)) as caught:
                self.post(timeout=0.3)
        self.assertTrue(transport._timed_out(caught.exception))
        self.assertEqual(len(self.server.seen), 2)
        self.assertIs(Handler.do_POST, original)

    def test_error_statuses_raise_with_code_headers_and_body(self):
        self.server.replies.append((429, {"Retry-After": "2"}, b'{"error":"slow down"}'))
        with self.assertRaises(HTTPError) as caught:
            self.post()
        self.assertEqual(caught.exception.code, 429)
        self.assertEqual(caught.exception.headers.get("Retry-After"), "2")
        self.assertEqual(caught.exception.read(), b'{"error":"slow down"}')
        caught.exception.close()
        # 错误响应读完了，连接照样留着用。
        self.post()
        self.assertEqual(self.connections(), 1)

    def test_an_unread_reply_does_not_leave_its_connection_for_reuse(self):
        self.server.replies.append((200, {}, b"x" * 4096))
        request = Request(self.url, data=b"{}", method="POST")
        with transport.urlopen(request, timeout=5) as response:
            self.assertEqual(response.read(10), b"x" * 10)
        self.post()
        self.assertEqual(self.connections(), 2)

    def test_idle_connections_expire(self):
        self.post()
        with patch("wxbot_framework.transport.IDLE_SECONDS", 0):
            self.post()
        self.assertEqual(self.connections(), 2)

    def test_proxy_and_redirect_go_through_urllib(self):
        plain = Mock(return_value="urllib 的响应")
        request = Request(self.url, data=b"{}", method="POST")
        with patch("wxbot_framework.transport._proxied", return_value=True), patch("wxbot_framework.transport._plain", plain):
            self.assertEqual(transport.urlopen(request, timeout=3), "urllib 的响应")
        plain.assert_called_once_with(request, 3)
        self.assertEqual(self.server.seen, [])
        self.server.replies.append((307, {"Location": self.url + "/moved"}, b""))
        with patch("wxbot_framework.transport._plain", plain):
            self.assertEqual(transport.urlopen(request, timeout=3), "urllib 的响应")
        self.assertEqual(plain.call_count, 2)

    def test_proxy_settings_decide_whether_a_host_is_reached_directly(self):
        patch.stopall()
        for proxies, bypass, expected in (({}, False, False), ({"https": "http://proxy:8080"}, False, True),
                                          ({"https": "http://proxy:8080"}, True, False),
                                          ({"http": "http://proxy:8080"}, False, False)):
            with self.subTest(proxies=proxies, bypass=bypass), \
                    patch("wxbot_framework.transport._proxy_cache", (0.0, {})), \
                    patch("wxbot_framework.transport.urllib.request.getproxies", return_value=proxies), \
                    patch("wxbot_framework.transport.urllib.request.proxy_bypass", return_value=bypass):
                self.assertEqual(transport._proxied("https", "api.example.test"), expected)

    def test_model_requests_reuse_the_connection_and_retry_on_it(self):
        self.server.replies += [(200, {}, b'{"n":1}'), (503, {}, b"busy"), (200, {}, b'{"n":3}')]
        self.assertEqual(post_json(self.url, {"问": "一"}, 5, "dummy-test-key"), {"n": 1})
        with patch("wxbot_framework.llm._pause") as slept, self.assertLogs("LLM", level="WARNING"):
            self.assertEqual(post_json(self.url, {"问": "二"}, 5, "dummy-test-key", retries=1), {"n": 3})
        slept.assert_called_once_with(0.5)
        self.assertEqual([json.loads(row["body"]) for row in self.server.seen], [{"问": "一"}, {"问": "二"}, {"问": "二"}])
        self.assertEqual(self.server.seen[0]["headers"]["authorization"], "Bearer dummy-test-key")
        self.assertEqual(self.connections(), 1)
        self.server.replies.append((401, {}, b'{"error":"dummy-test-key is wrong"}'))
        with self.assertRaises(LLMError) as caught:
            post_json(self.url, {}, 5, "dummy-test-key", retries=1)
        self.assertEqual(caught.exception.status, 401)
        self.assertNotIn("dummy-test-key", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
