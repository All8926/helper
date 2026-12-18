"""战力查询的指令、配额和请求边界；不访问 sapi.run。"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import date
import json
import logging
from pathlib import Path
import tempfile
import unittest
import urllib.error
import urllib.request
from unittest.mock import Mock, patch

from plugins.hero_power import Plugin, _NoRedirect
from wxbot_framework.quoted import QuoteError
from wxbot_framework.sdk import CapabilityError
from wxbot_framework.room_behavior import command_blocked
from wxbot_framework.sdk import Message
from wxbot_framework.text import own_group_command

ROOM = "12345678@chatroom"
SENDER = "wxid_user"
GOLDEN = "孙悟空在安卓Q区，金标最低是天津市 11297，银标最低是雄安新区 8053，铜标最低是什背乡 1351。"
USAGE = "用法：/战力查询 英雄名 [区]\n例如：/战力查询 孙悟空 安卓Q区"
MISSING = "没有找到这个英雄。"
FAILURE = "战力查询暂时失败，请稍后再试。"
URLS = {
    ("孙悟空", "aqq"): "https://www.sapi.run/hero/select.php?hero=%E5%AD%99%E6%82%9F%E7%A9%BA&type=aqq",
    ("孙悟空", "iwx"): "https://www.sapi.run/hero/select.php?hero=%E5%AD%99%E6%82%9F%E7%A9%BA&type=iwx",
    ("孙悟空", "iqq"): "https://www.sapi.run/hero/select.php?hero=%E5%AD%99%E6%82%9F%E7%A9%BA&type=iqq",
    ("孙悟空 火星", "aqq"): "https://www.sapi.run/hero/select.php?hero=%E5%AD%99%E6%82%9F%E7%A9%BA+%E7%81%AB%E6%98%9F&type=aqq",
}


def card(label, name="孙悟空", province=11297, city=8053, area=1351):
    return f"{name}在{label}，金标最低是天津市 {province}，银标最低是雄安新区 {city}，铜标最低是什背乡 {area}。"


def payload(**overrides):
    data = {
        "name": "孙悟空",
        "province": "天津市",
        "provincePower": 11297,
        "city": "雄安新区",
        "cityPower": 8053,
        "area": "什背乡",
        "areaPower": 1351,
    }
    data.update(overrides)
    return {"code": 200, "data": data}


class RoomOptions:
    def __init__(self, limit=10, admins=()):
        self.limit = limit
        self.admins = list(admins)

    def plugin_options(self, room, name):
        if name != "hero_power" or not str(room).endswith("@chatroom"):
            return {}
        return {"daily_limit": self.limit, "admins": list(self.admins)}


class Context:
    def __init__(self, config, usage_path):
        self.config = config
        self._usage_path = usage_path
        self.logger = logging.getLogger("hero_power_test")
        self.sent = []
        self.quotes = []
        self.mentions = []
        self.plain = []
        self.succeeds = True

    def reply_quote(self, message, text, **_kwargs):
        self.quotes.append(message)
        self.sent.append(text)
        return self.succeeds

    def reply_at(self, message, text, **_kwargs):
        self.mentions.append((message, text))
        self.sent.append(text)
        return self.succeeds

    def reply(self, message, text, **_kwargs):
        self.plain.append((message, text))
        self.sent.append(text)
        return self.succeeds


class Admins:
    groups = {ROOM}
    account = "wxid_robot"

    @staticmethod
    def room_admins(room):
        return {"wxid_admin"}


def opened(payload_value, status=200):
    raw = payload_value if isinstance(payload_value, bytes) else json.dumps(payload_value, ensure_ascii=False).encode("utf-8")
    body = Mock()
    body.status = status
    body.read.return_value = raw
    handle = Mock()
    handle.__enter__ = Mock(return_value=body)
    handle.__exit__ = Mock(return_value=False)
    return handle, body


def opener_for(payload_value, status=200):
    handle, body = opened(payload_value, status)
    opener = Mock()
    opener.open.return_value = handle
    opener.body = body
    return opener


class HeroPowerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def make(self, limit=10, *, usage=True, admins=()):
        usage_path = self.root / "token_usage.json" if usage else None
        ctx = Context({}, usage_path)
        ctx._members = RoomOptions(limit, admins)
        plugin = Plugin()
        plugin.on_load(ctx)
        return plugin, ctx

    def msg(self, text, sender=SENDER, chat=ROOM, **extra):
        return Message(text=text, chat_id=chat, sender_id=sender, is_group=extra.pop("is_group", True),
                       is_self=extra.pop("is_self", False), type=extra.pop("type", 1), data=extra.pop("data", {}))

    @contextmanager
    def network(self, opener):
        with patch("urllib.request.urlopen", side_effect=AssertionError("不访问真实接口")) as urlopen, \
                patch("urllib.request.build_opener", return_value=opener) as build:
            yield urlopen, build

    def assert_request(self, opener, urlopen, hero, platform):
        urlopen.assert_not_called()
        request = opener.open.call_args.args[0]
        self.assertEqual(opener.open.call_args.kwargs, {"timeout": 8})
        self.assertEqual(request.get_method(), "GET")
        self.assertIsNone(request.data)
        self.assertEqual(request.full_url, URLS[(hero, platform)])
        headers = {name.lower(): value for name, value in request.header_items()}
        self.assertEqual(headers["user-agent"], "helper-hero-power")
        self.assertEqual(headers["accept"], "application/json")
        self.assertNotIn(SENDER, request.full_url)
        self.assertNotIn(SENDER, " ".join(headers.values()))
        opener.body.read.assert_called_with(64 * 1024 + 1)

    def test_android_q_aliases_and_glued_suffix_use_one_query(self):
        texts = (
            "/战力查询 孙悟空 安卓Q区",
            "/战力查询 孙悟空 安Q",
            "/战力查询 孙悟空 安卓QQ区",
            "/战力查询 孙悟空 安q",
            "/战力查询孙悟空安卓Q区",
            "/战力查询孙悟空aqq",
            "/战力查询 孙悟空 安卓Ｑ区",
        )
        plugin, ctx = self.make(limit=20)
        opener = opener_for(payload())
        with self.network(opener) as (urlopen, build):
            for text in texts:
                with self.subTest(text=text):
                    before = len(ctx.sent)
                    plugin.on_message(self.msg(text), ctx)
                    self.assertEqual(ctx.sent[before:], [GOLDEN])
                    self.assertEqual(card("安卓Q区"), GOLDEN)
                    self.assert_request(opener, urlopen, "孙悟空", "aqq")
            handler = build.call_args.args[0]
            self.assertIsInstance(handler, _NoRedirect)
            self.assertIsNone(handler.redirect_request(
                urllib.request.Request(URLS[("孙悟空", "aqq")]), None, 302, "Found", {}, "https://127.0.0.1/secret"))

    def test_ios_regions_use_their_labels(self):
        cases = (
            ("/战力查询 孙悟空 苹果微区", "iwx", "ios微区"),
            ("/战力查询 孙悟空 ios微信区", "iwx", "ios微区"),
            ("/战力查询 孙悟空 苹果q区", "iqq", "iosQ区"),
        )
        plugin, ctx = self.make()
        opener = opener_for(payload())
        with self.network(opener) as (urlopen, _build):
            for text, platform, label in cases:
                with self.subTest(text=text):
                    plugin.on_message(self.msg(text), ctx)
                    self.assertEqual(ctx.sent[-1], card(label))
                    self.assert_request(opener, urlopen, "孙悟空", platform)

    def test_missing_region_and_incomplete_word_default_to_android_q(self):
        plugin, ctx = self.make()
        opener = opener_for(payload())
        with self.network(opener) as (urlopen, _build):
            for text in ("/战力查询 孙悟空", "/战力查询 孙悟空 安卓"):
                with self.subTest(text=text):
                    plugin.on_message(self.msg(text), ctx)
                    self.assertEqual(ctx.sent[-1], GOLDEN)
                    self.assert_request(opener, urlopen, "孙悟空", "aqq")

    def test_chinese_parentheses_query_the_same_hero_as_english(self):
        cases = (
            ("/战力查询 元流之子(坦克)", "元流之子(坦克)", "aqq"),
            ("/战力查询 元流之子（坦克）", "元流之子(坦克)", "aqq"),
            ("/战力查询 元流之子（法师） iosQ区", "元流之子(法师)", "iqq"),
            ("/战力查询元流之子（法师）安卓Q区", "元流之子(法师)", "aqq"),
        )
        plugin, ctx = self.make()
        opener = opener_for(payload(name="元流之子(坦克)"))
        with self.network(opener) as (urlopen, _build):
            for text, hero, platform in cases:
                with self.subTest(text=text):
                    plugin.on_message(self.msg(text), ctx)
                    urlopen.assert_not_called()
                    request = opener.open.call_args.args[0]
                    query = urllib.parse.parse_qs(urllib.parse.urlsplit(request.full_url).query)
                    self.assertEqual(query["hero"], [hero])
                    self.assertEqual(query["type"], [platform])

    def test_rewrite_accepts_chinese_parentheses(self):
        plugin, ctx = self.make()
        ctx.phrase_config_path = self.root / "phrase_config.json"
        ctx.phrase_config_path.write_text(json.dumps({
            "enabled": True, "base_url": "https://llm.example.test/v1", "api_key": "secret",
            "model": "Doubao-Seed-2.0-mini", "timeout_seconds": 8}), encoding="utf-8")
        spoken = "哎跟你们说，元流之子（坦克）安卓Q区的战力哦！天津市金标11297，雄安新区银标8053，什背乡铜标1351！"
        body = {"choices": [{"message": {"content": spoken}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 11, "completion_tokens": 19, "total_tokens": 30}}
        opener = opener_for(payload(name="元流之子(坦克)"))
        with self.network(opener), patch("wxbot_framework.phrase.post_json", return_value=body):
            plugin.on_message(self.msg("/战力查询 元流之子（坦克）"), ctx)
        self.assertEqual(ctx.sent[-1], spoken)
        request = opener.open.call_args.args[0]
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(request.full_url).query)
        self.assertEqual(query["hero"], ["元流之子(坦克)"])

    def test_unknown_region_word_stays_inside_the_hero(self):
        plugin, ctx = self.make()
        opener = opener_for(payload(name="齐天大圣"))
        with self.network(opener) as (urlopen, _build):
            plugin.on_message(self.msg("/战力查询 孙悟空 火星"), ctx)
        self.assertEqual(ctx.sent[-1], card("安卓Q区", name="齐天大圣"))
        self.assert_request(opener, urlopen, "孙悟空 火星", "aqq")

    def test_bare_command_replies_with_usage_and_does_not_call_http(self):
        plugin, ctx = self.make(limit=1)
        opener = Mock()
        opener.open.side_effect = AssertionError("不应请求接口")
        with self.network(opener) as (urlopen, _build):
            for text in ("/战力查询", "  /战力查询  ", "/战力查询 安卓Q区"):
                with self.subTest(text=text):
                    plugin.on_message(self.msg(text), ctx)
                    self.assertEqual(ctx.sent[-1], USAGE)
            urlopen.assert_not_called()
            opener.open.assert_not_called()
        self.assertFalse((self.root / "hero_power.json").exists())
        opener.open.side_effect = None
        opener.open.return_value = opened(payload())[0]
        opener.body = opener.open.return_value.__enter__.return_value
        with self.network(opener):
            plugin.on_message(self.msg("/战力查询 孙悟空"), ctx)
        self.assertEqual(ctx.sent[-1], GOLDEN)

    def test_unknown_hero_does_not_consume_the_daily_limit(self):
        plugin, ctx = self.make(limit=1)
        opener = Mock()
        first, _body = opened({"code": 400, "data": None, "msg": "未找到相关结果"})
        second, body = opened(payload())
        opener.open.side_effect = [first, second]
        opener.body = body
        with self.network(opener) as (urlopen, _build):
            with self.assertNoLogs("hero_power_test", level="WARNING"):
                plugin.on_message(self.msg("/战力查询 孙悟空"), ctx)
            self.assertEqual(ctx.sent, [MISSING])
            plugin.on_message(self.msg("/战力查询 孙悟空"), ctx)
            urlopen.assert_not_called()
        self.assertEqual(ctx.sent[-1], GOLDEN)
        saved = json.loads((self.root / "hero_power.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["counts"], {ROOM: {SENDER: 1}})

    def test_each_room_has_its_own_limit_and_the_count_resets_the_next_day(self):
        plugin, ctx = self.make(limit=2)
        day = {"value": date(2026, 12, 17)}
        plugin.today = lambda: day["value"]
        other = "222@chatroom"
        opener = opener_for(payload())
        with self.network(opener) as (urlopen, _build):
            plugin.on_message(self.msg("/战力查询 孙悟空", chat=ROOM), ctx)
            plugin.on_message(self.msg("/战力查询 孙悟空", chat=ROOM), ctx)
            plugin.on_message(self.msg("/战力查询 孙悟空", chat=ROOM), ctx)
            self.assertEqual(opener.open.call_count, 2)
            self.assertEqual(ctx.sent[-1], "你今天的2次战力查询已用完")
            plugin.on_message(self.msg("/战力查询 孙悟空", chat=other), ctx)
            plugin.on_message(self.msg("/战力查询 孙悟空", chat="wxid_friend", is_group=False), ctx)
            self.assertEqual(opener.open.call_count, 4)
            urlopen.assert_not_called()
        saved = json.loads((self.root / "hero_power.json").read_text(encoding="utf-8"))
        self.assertEqual(saved, {"day": "2026-12-17", "counts": {
            ROOM: {SENDER: 2}, other: {SENDER: 1}, "wxid_friend": {SENDER: 1}}})
        day["value"] = date(2026, 12, 18)
        with self.network(opener) as (urlopen, _build):
            plugin.on_message(self.msg("/战力查询 孙悟空"), ctx)
            urlopen.assert_not_called()
        self.assertEqual(ctx.sent[-1], GOLDEN)
        self.assertEqual(opener.open.call_count, 5)
        saved = json.loads((self.root / "hero_power.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["day"], "2026-12-18")
        self.assertEqual(saved["counts"], {ROOM: {SENDER: 1}})

    def test_false_reply_does_not_increment(self):
        plugin, ctx = self.make(limit=1)
        ctx.succeeds = False
        opener = opener_for(payload())
        with self.network(opener) as (urlopen, _build):
            plugin.on_message(self.msg("/战力查询 孙悟空"), ctx)
            urlopen.assert_not_called()
        self.assertEqual(ctx.sent, [GOLDEN])
        self.assertFalse((self.root / "hero_power.json").exists())
        ctx.succeeds = True
        with self.network(opener):
            plugin.on_message(self.msg("/战力查询 孙悟空"), ctx)
            plugin.on_message(self.msg("/战力查询 孙悟空"), ctx)
        self.assertEqual(ctx.sent[-2], GOLDEN)
        self.assertEqual(ctx.sent[-1], "你今天的1次战力查询已用完")
        self.assertEqual(opener.open.call_count, 2)

    def test_digit_string_power_formats_as_an_integer(self):
        plugin, ctx = self.make()
        opener = opener_for(payload(provincePower="7274"))
        with self.network(opener) as (urlopen, _build):
            plugin.on_message(self.msg("/战力查询 孙悟空"), ctx)
        self.assertEqual(ctx.sent[-1], card("安卓Q区", province=7274))
        self.assertNotIn('"7274"', ctx.sent[-1])
        self.assert_request(opener, urlopen, "孙悟空", "aqq")

    def test_bad_responses_do_not_count_or_show_the_api_message(self):
        cases = {
            "network": urllib.error.URLError("secret-body"),
            "integral-float": payload(provincePower=11297.0),
            "other-code": {"code": 400, "data": None, "msg": "secret-body"},
            "missing-place": payload(province=""),
            "oversize": b"x" * (64 * 1024 + 1),
            "bad-json": b"{",
        }
        for name, item in cases.items():
            with self.subTest(name=name):
                folder = self.root / name
                folder.mkdir()
                plugin, ctx = self.make(limit=1)
                plugin.quota.path = folder / "hero_power.json"
                opener = Mock()
                if isinstance(item, BaseException):
                    opener.open.side_effect = item
                else:
                    handle, body = opened(item)
                    opener.open.return_value = handle
                    opener.body = body
                with self.network(opener) as (urlopen, _build):
                    with self.assertLogs("hero_power_test", level="WARNING") as logs:
                        plugin.on_message(self.msg("/战力查询 孙悟空"), ctx)
                    urlopen.assert_not_called()
                self.assertEqual(ctx.sent, [FAILURE])
                self.assertNotIn("secret-body", ctx.sent[-1])
                self.assertNotIn("secret-body", "\n".join(logs.output))
                self.assertFalse((folder / "hero_power.json").exists())
                success = opener_for(payload())
                with self.network(success):
                    plugin.on_message(self.msg("/战力查询 孙悟空"), ctx)
                self.assertEqual(ctx.sent[-1], GOLDEN)

    def test_corrupt_file_starts_empty_and_memory_quota_has_no_file(self):
        plugin, ctx = self.make(limit=1)
        path = self.root / "hero_power.json"
        path.write_text("{", encoding="utf-8")
        opener = opener_for(payload())
        with self.network(opener):
            plugin.on_message(self.msg("/战力查询 孙悟空"), ctx)
        self.assertEqual(ctx.sent[-1], GOLDEN)
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(saved["counts"], {ROOM: {SENDER: 1}})

        before = path.read_text(encoding="utf-8")
        memory_plugin, memory_ctx = self.make(limit=1, usage=False)
        memory_opener = opener_for(payload())
        with self.network(memory_opener):
            memory_plugin.on_message(self.msg("/战力查询 孙悟空", sender=""), memory_ctx)
            memory_plugin.on_message(self.msg("/战力查询 孙悟空", sender=""), memory_ctx)
        self.assertEqual(memory_ctx.sent[0], GOLDEN)
        self.assertEqual(memory_ctx.sent[1], "你今天的1次战力查询已用完")
        self.assertEqual(memory_opener.open.call_count, 1)
        self.assertIsNone(memory_plugin.quota.path)
        self.assertEqual(path.read_text(encoding="utf-8"), before)

        named, named_ctx = self.make(limit=1)
        named.quota.path = self.root / "unknown" / "hero_power.json"
        with self.network(opener_for(payload())):
            named.on_message(self.msg("/战力查询 孙悟空", sender=""), named_ctx)
        unknown = json.loads(named.quota.path.read_text(encoding="utf-8"))
        self.assertEqual(unknown["counts"], {ROOM: {"unknown": 1}})

    def test_replies_quote_the_original_message(self):
        plugin, ctx = self.make()
        message = self.msg("/战力查询 孙悟空")
        opener = opener_for(payload())
        with self.network(opener):
            plugin.on_message(message, ctx)
        self.assertEqual(ctx.quotes, [message])
        self.assertEqual(ctx.mentions, [])
        self.assertEqual(ctx.plain, [])
        self.assertEqual(ctx.sent, [GOLDEN])

    def test_missing_quote_target_mentions_the_sender_and_still_counts(self):
        plugin, ctx = self.make(limit=1)
        message = self.msg("/战力查询 孙悟空")

        def unavailable(message, text, **_kwargs):
            raise QuoteError("原消息缺少有效的微信服务器消息编号")

        ctx.reply_quote = unavailable
        opener = opener_for(payload())
        with self.network(opener) as (urlopen, _build):
            with self.assertLogs("hero_power_test", level="INFO") as logs:
                plugin.on_message(message, ctx)
            urlopen.assert_not_called()
        self.assertEqual(ctx.quotes, [])
        self.assertEqual(ctx.mentions, [(message, GOLDEN)])
        self.assertEqual(ctx.plain, [])
        self.assertIn("改为艾特", "\n".join(logs.output))
        with self.network(opener):
            plugin.on_message(self.msg("/战力查询 孙悟空"), ctx)
        self.assertEqual(ctx.sent[-1], "你今天的1次战力查询已用完")
        self.assertEqual(ctx.plain, [])
        self.assertEqual(opener.open.call_count, 1)

    def test_private_chat_without_quote_sends_plain_text(self):
        plugin, ctx = self.make()
        message = self.msg("/战力查询 孙悟空", chat="wxid_friend", is_group=False)

        def unavailable(message, text, **_kwargs):
            raise QuoteError("原消息缺少有效的微信服务器消息编号")

        ctx.reply_quote = unavailable
        opener = opener_for(payload())
        with self.network(opener):
            plugin.on_message(message, ctx)
        self.assertEqual(ctx.mentions, [])
        self.assertEqual(ctx.plain, [(message, GOLDEN)])

    def test_group_mention_failure_sends_plain_text(self):
        plugin, ctx = self.make(limit=1)
        message = self.msg("/战力查询 孙悟空")

        def unavailable(message, text, **_kwargs):
            raise CapabilityError("当前后端尚未开放原生引用回复")

        def cannot_mention(message, text, **_kwargs):
            raise ValueError("艾特显示昵称必须与成员列表一一对应，且每个昵称最多 64 字符")

        ctx.reply_quote = unavailable
        ctx.reply_at = cannot_mention
        opener = opener_for(payload())
        with self.network(opener):
            plugin.on_message(message, ctx)
        self.assertEqual(ctx.mentions, [])
        self.assertEqual(ctx.plain, [(message, GOLDEN)])
        with self.network(opener):
            plugin.on_message(self.msg("/战力查询 孙悟空"), ctx)
        self.assertEqual(ctx.sent[-1], "你今天的1次战力查询已用完")
        self.assertEqual(opener.open.call_count, 1)

    def test_unrelated_bot_and_own_messages_are_ignored(self):
        plugin, ctx = self.make()
        opener = Mock()
        opener.open.side_effect = AssertionError("不应请求接口")
        with self.network(opener) as (urlopen, _build):
            plugin.on_message(self.msg("echo 好的"), ctx)
            plugin.on_message(self.msg("你好"), ctx)
            plugin.on_message(self.msg("/关闭对话"), ctx)
            plugin.on_message(self.msg("/战力查询 孙悟空", is_self=True), ctx)
            plugin.on_message(self.msg("/战力查询 孙悟空", data={"bot_generated": True}), ctx)
            plugin.on_message(self.msg("/战力查询 孙悟空", type=3), ctx)
            urlopen.assert_not_called()
            opener.open.assert_not_called()
        self.assertEqual(ctx.sent, [])

    def test_group_members_can_query_while_other_slash_commands_stay_blocked(self):
        member = {"chat_id": ROOM, "sender_id": "wxid_member", "is_group": True, "type": 1,
                  "data": {"sender_role": "member"}}
        store = Admins()
        self.assertFalse(command_blocked(store, Message(text="/战力查询 孙悟空", **member)))
        self.assertFalse(command_blocked(store, Message(text="/战力查询孙悟空安卓Q区", **member)))
        self.assertTrue(command_blocked(store, Message(text="/关闭对话", **member)))
        self.assertTrue(own_group_command("/战力查询"))
        self.assertTrue(own_group_command("/战力查询 孙悟空"))
        self.assertTrue(own_group_command("/战力查询孙悟空安卓Q区"))
        self.assertFalse(own_group_command("孙悟空"))

    def test_room_admins_skip_the_limit_for_that_room_only(self):
        plugin, ctx = self.make(limit=1, admins=(SENDER,))
        opener = opener_for(payload())
        with self.network(opener):
            plugin.on_message(self.msg("/战力查询 孙悟空"), ctx)
            plugin.on_message(self.msg("/战力查询 孙悟空"), ctx)
            plugin.on_message(self.msg("/战力查询 孙悟空", sender="wxid_other"), ctx)
            plugin.on_message(self.msg("/战力查询 孙悟空", sender="wxid_other"), ctx)
        self.assertEqual(opener.open.call_count, 3)
        self.assertEqual(ctx.sent[-1], "你今天的1次战力查询已用完")
        self.assertFalse((self.root / "hero_power.json").exists() and
                         json.loads((self.root / "hero_power.json").read_text(encoding="utf-8"))["counts"].get(ROOM, {}).get(SENDER))
        saved = json.loads((self.root / "hero_power.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["counts"], {ROOM: {"wxid_other": 1}})

    def test_phrase_rewrite_keeps_the_facts_and_counts_toward_today(self):
        from wxbot_framework.token_usage import open_usage
        plugin, ctx = self.make()
        ctx.phrase_config_path = self.root / "phrase_config.json"
        ctx.phrase_config_path.write_text(json.dumps({
            "enabled": True, "base_url": "https://llm.example.test/v1", "api_key": "secret",
            "model": "Doubao-Seed-2.0-mini", "timeout_seconds": 8}), encoding="utf-8")
        spoken = "孙悟空在安卓Q区的战力，天津市是11297，雄安新区是8053，什背乡是1351。"
        body = {"choices": [{"message": {"content": spoken}}],
                "usage": {"prompt_tokens": 11, "completion_tokens": 19, "total_tokens": 30}}
        opener = opener_for(payload())
        with self.network(opener), patch("wxbot_framework.phrase.post_json", return_value=body) as post:
            plugin.on_message(self.msg("/战力查询 孙悟空"), ctx)
        self.assertEqual(ctx.sent[-1], spoken)
        self.assertEqual(post.call_args.args[0], "https://llm.example.test/v1/chat/completions")
        sent = json.dumps(post.call_args.args[1], ensure_ascii=False)
        self.assertNotIn("人格", sent)
        self.assertIn("金标  天津市  11297", sent)
        self.assertIn("银标  雄安新区  8053", sent)
        self.assertIn("铜标  什背乡  1351", sent)
        view = open_usage(self.root / "token_usage.json").snapshot()
        self.assertEqual(view["calls"], 1)
        self.assertEqual(view["total"], 30)
        entry = view["days"][0]["entries"][0]
        self.assertEqual(entry["role"], "战力口语")
        self.assertEqual(entry["model"], "Doubao-Seed-2.0-mini")

    def test_bad_phrase_is_recorded_then_replaced_with_the_plain_sentence(self):
        plugin, ctx = self.make()
        ctx.phrase_config_path = self.root / "phrase_config.json"
        ctx.phrase_config_path.write_text(json.dumps({
            "enabled": True, "base_url": "https://llm.example.test/v1", "api_key": "secret",
            "model": "Doubao-Seed-2.0-mini", "timeout_seconds": 8}), encoding="utf-8")
        body = {"choices": [{"message": {"content": "孙悟空挺低的。"}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}
        opener = opener_for(payload())
        with self.network(opener), patch("wxbot_framework.phrase.post_json", return_value=body):
            with self.assertLogs("hero_power_test", level="INFO") as logs:
                plugin.on_message(self.msg("/战力查询 孙悟空"), ctx)
        self.assertEqual(ctx.sent[-1], GOLDEN)
        self.assertIn("战力口语改写未采用：缺少", "\n".join(logs.output))
        self.assertIn("模型原文：孙悟空挺低的。", "\n".join(logs.output))
        from wxbot_framework.token_usage import open_usage
        self.assertEqual(open_usage(self.root / "token_usage.json").snapshot()["calls"], 1)

    def test_full_daily_model_quota_skips_the_rewrite(self):
        from wxbot_framework.token_usage import open_usage
        plugin, ctx = self.make()
        book = open_usage(self.root / "token_usage.json")
        book.set_limits(1, 0)
        book.record({"usage": {"prompt_tokens": 1, "completion_tokens": 0, "total_tokens": 1}}, "seed", role="对话")
        ctx.phrase_config_path = self.root / "phrase_config.json"
        ctx.phrase_config_path.write_text(json.dumps({
            "enabled": True, "base_url": "https://llm.example.test/v1", "api_key": "secret",
            "model": "Doubao-Seed-2.0-mini", "timeout_seconds": 8}), encoding="utf-8")
        opener = opener_for(payload())
        with self.network(opener), patch("wxbot_framework.phrase.post_json", side_effect=AssertionError("不应调用")):
            plugin.on_message(self.msg("/战力查询 孙悟空"), ctx)
        self.assertEqual(ctx.sent[-1], GOLDEN)
        self.assertEqual(book.snapshot()["calls"], 1)

    def test_on_load_accepts_an_empty_config_and_room_options_reject_bad_limits(self):
        Plugin().on_load(Context({}, None))
        from wxbot_framework.room_behavior import BehaviorError, normalize_plugin_options
        self.assertEqual(
            normalize_plugin_options({"hero_power": {"daily_limit": 10, "admins": ["wxid_admin"]}}),
            {"hero_power": {"daily_limit": 10, "admins": ["wxid_admin"]}})
        for value in (0, 201, "10"):
            with self.subTest(value=value):
                with self.assertRaises(BehaviorError):
                    normalize_plugin_options({"hero_power": {"daily_limit": value}})


if __name__ == "__main__":
    unittest.main()
