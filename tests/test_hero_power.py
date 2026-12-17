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
from wxbot_framework.room_behavior import command_blocked
from wxbot_framework.sdk import Message
from wxbot_framework.text import own_group_command

ROOM = "12345678@chatroom"
SENDER = "wxid_user"
GOLDEN = "孙悟空 安卓Q区：\n金标  天津市  11297\n银标  雄安新区  8053\n铜标  什背乡  1351"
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
    return f"{name} {label}：\n金标  天津市  {province}\n银标  雄安新区  {city}\n铜标  什背乡  {area}"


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


class Context:
    def __init__(self, config, usage_path):
        self.config = config
        self._usage_path = usage_path
        self.logger = logging.getLogger("hero_power_test")
        self.sent = []
        self.succeeds = True

    def reply(self, message, text, **_kwargs):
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

    def make(self, limit=10, *, usage=True):
        config = {} if limit is None else {"daily_limit": limit}
        usage_path = self.root / "token_usage.json" if usage else None
        ctx = Context(config, usage_path)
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
        self.assertEqual(saved["counts"], {SENDER: 1})

    def test_daily_limit_is_shared_across_chats_and_resets_on_the_next_date(self):
        plugin, ctx = self.make(limit=2)
        day = {"value": date(2026, 12, 17)}
        plugin.today = lambda: day["value"]
        opener = opener_for(payload())
        with self.network(opener) as (urlopen, _build):
            plugin.on_message(self.msg("/战力查询 孙悟空", chat=ROOM), ctx)
            plugin.on_message(self.msg("/战力查询 孙悟空", chat="wxid_friend", is_group=False), ctx)
            self.assertEqual(opener.open.call_count, 2)
            plugin.on_message(self.msg("/战力查询 孙悟空", chat="222@chatroom"), ctx)
            self.assertEqual(opener.open.call_count, 2)
            urlopen.assert_not_called()
        self.assertEqual(ctx.sent[-1], "今天的战力查询已经用完，每人每天 2 次。")
        saved = json.loads((self.root / "hero_power.json").read_text(encoding="utf-8"))
        self.assertEqual(saved, {"day": "2026-12-17", "counts": {SENDER: 2}})
        day["value"] = date(2026, 12, 18)
        with self.network(opener) as (urlopen, _build):
            plugin.on_message(self.msg("/战力查询 孙悟空"), ctx)
            urlopen.assert_not_called()
        self.assertEqual(ctx.sent[-1], GOLDEN)
        self.assertEqual(opener.open.call_count, 3)
        saved = json.loads((self.root / "hero_power.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["day"], "2026-12-18")
        self.assertEqual(saved["counts"], {SENDER: 1})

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
        self.assertEqual(ctx.sent[-1], "今天的战力查询已经用完，每人每天 1 次。")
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
        self.assertEqual(saved["counts"], {SENDER: 1})

        before = path.read_text(encoding="utf-8")
        memory_plugin, memory_ctx = self.make(limit=1, usage=False)
        memory_opener = opener_for(payload())
        with self.network(memory_opener):
            memory_plugin.on_message(self.msg("/战力查询 孙悟空", sender=""), memory_ctx)
            memory_plugin.on_message(self.msg("/战力查询 孙悟空", sender=""), memory_ctx)
        self.assertEqual(memory_ctx.sent[0], GOLDEN)
        self.assertEqual(memory_ctx.sent[1], "今天的战力查询已经用完，每人每天 1 次。")
        self.assertEqual(memory_opener.open.call_count, 1)
        self.assertIsNone(memory_plugin.quota.path)
        self.assertEqual(path.read_text(encoding="utf-8"), before)

        named, named_ctx = self.make(limit=1)
        named.quota.path = self.root / "unknown" / "hero_power.json"
        with self.network(opener_for(payload())):
            named.on_message(self.msg("/战力查询 孙悟空", sender=""), named_ctx)
        unknown = json.loads(named.quota.path.read_text(encoding="utf-8"))
        self.assertEqual(unknown["counts"], {"unknown": 1})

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

    def test_on_load_accepts_an_empty_config_and_rejects_bad_limits(self):
        plugin = Plugin()
        plugin.on_load(Context({}, None))
        self.assertEqual(plugin.limit, 10)
        for value in (0, 201, "10"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    Plugin().on_load(Context({"daily_limit": value}, None))


if __name__ == "__main__":
    unittest.main()
