"""模型连通测试：沿用已保存密钥，并按真实地址发请求。不访问外网。"""
import unittest
from unittest.mock import patch

from wxbot_framework.llm import LLMError
from wxbot_framework.model_probe import probe


CHAT = {"base_url": "https://api.deepseek.com", "model": "deepseek-flash", "timeout_seconds": 20,
        "max_tokens": 512, "json_mode": True, "extra_body": {}}


class ProbeTests(unittest.TestCase):
    def test_empty_key_uses_the_saved_one(self):
        seen = {}

        def chat(self, system, user, tools=(), **kwargs):
            seen["key"] = self.api_key
            seen["endpoint"] = self.endpoint
            return "pong"

        with patch("wxbot_framework.llm.LLMClient.chat", chat):
            result = probe("llm", dict(CHAT, api_key=""), {"api_key": "saved-key"})
        self.assertTrue(result["ok"])
        self.assertEqual(seen["key"], "saved-key")
        self.assertTrue(seen["endpoint"].endswith("/chat/completions"))

    def test_cleared_key_is_reported_without_a_request(self):
        result = probe("llm", dict(CHAT, api_key="", clear_api_key=True), {"api_key": "saved-key"})
        self.assertFalse(result["ok"])
        self.assertIn("api_key", result["message"])

    def test_memory_urls_are_used_as_written_and_vector_can_be_skipped(self):
        seen = {}

        def chat(self, system, user, tools=(), **kwargs):
            seen["endpoint"] = self.endpoint
            return "pong"

        with patch("wxbot_framework.llm.LLMClient.chat", chat):
            result = probe("memory", {
                "base_url": "https://ark.cn-beijing.volces.com/api/v3/chat/completions",
                "model": "doubao-seed", "api_key": "secret", "timeout_seconds": 20, "max_tokens": 200,
                "embedding": {"base_url": "", "model": "", "api_key": "", "timeout_seconds": 8},
            }, {})
        self.assertTrue(result["ok"])
        self.assertEqual(seen["endpoint"], "https://ark.cn-beijing.volces.com/api/v3/chat/completions")
        self.assertIn("向量检索：未填写", result["message"])

    def test_vector_failure_is_shown_beside_a_successful_chat_probe(self):
        def chat(self, system, user, tools=(), **kwargs):
            return "pong"

        def embed(options, texts):
            raise LLMError("向量 HTTP 401")

        with patch("wxbot_framework.llm.LLMClient.chat", chat), \
                patch("wxbot_framework.memory.embed_texts", embed):
            result = probe("memory", {
                "base_url": "https://example.com/v1/chat/completions",
                "model": "demo", "api_key": "secret", "timeout_seconds": 20, "max_tokens": 200,
                "embedding": {"base_url": "https://example.com/v1/embeddings", "model": "embed",
                              "api_key": "secret", "timeout_seconds": 8},
            }, {})
        self.assertFalse(result["ok"])
        self.assertIn("整理对话：已连通", result["message"])
        self.assertIn("向量 HTTP 401", result["message"])

    def test_decision_posts_to_the_given_address(self):
        seen = {}

        def post(url, payload, timeout, api_key, label="大模型"):
            seen["url"] = url
            seen["key"] = api_key
            return {"answers": {"speak": {"noul": 0.2}}}

        with patch("wxbot_framework.llm.post_json", post):
            result = probe("decision", {
                "base_url": "https://example.com/v1/decisions", "model": "judge", "api_key": "",
                "timeout_seconds": 20, "enabled": False,
                "fallback": {"speak": 0.3, "voice": 0.3, "sing": 0},
            }, {"api_key": "saved-decision"})
        self.assertTrue(result["ok"], result["message"])
        self.assertEqual(seen["url"], "https://example.com/v1/decisions")
        self.assertEqual(seen["key"], "saved-decision")

    def test_phrase_probe_uses_the_saved_key_and_chat_endpoint(self):
        seen = {}

        def post(url, payload, timeout, api_key, label="大模型"):
            seen["url"] = url
            seen["key"] = api_key
            seen["model"] = payload["model"]
            seen["label"] = label
            return {"choices": [{"message": {"content": "pong"}}]}

        with patch("wxbot_framework.llm.post_json", post):
            result = probe("phrase", {
                "base_url": "https://llm.example.test/v1", "model": "Doubao-Seed-2.0-mini",
                "api_key": "", "timeout_seconds": 8, "enabled": False,
            }, {"api_key": "saved-phrase"})
        self.assertTrue(result["ok"], result["message"])
        self.assertEqual(result["message"], "已连通")
        self.assertEqual(seen["url"], "https://llm.example.test/v1/chat/completions")
        self.assertEqual(seen["key"], "saved-phrase")
        self.assertEqual(seen["model"], "Doubao-Seed-2.0-mini")
        self.assertEqual(seen["label"], "战力口语")

    def test_phrase_probe_reports_a_missing_key_without_a_request(self):
        result = probe("phrase", {
            "base_url": "https://llm.example.test/v1", "model": "Doubao-Seed-2.0-mini",
            "api_key": "", "clear_api_key": True, "timeout_seconds": 8,
        }, {"api_key": "saved-phrase"})
        self.assertFalse(result["ok"])
        self.assertIn("api_key", result["message"])

    def test_fish_voice_checks_one_page(self):
        seen = {}

        def request(self, path, *, payload=None, limit):
            seen["path"] = path
            return b"{}"

        with patch("wxbot_framework.tts.FishTTS._request", request):
            result = probe("tts", {
                "provider": "fish", "base_url": "https://api.fish.audio", "model": "s2.1-pro-free",
                "api_key": "secret-key", "default_voice": "", "timeout_seconds": 20, "max_chars_per_clip": 80,
            }, {})
        self.assertTrue(result["ok"], result["message"])
        self.assertIn("page_size=1", seen["path"])
