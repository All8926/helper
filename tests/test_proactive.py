"""未点名回应：有人说完等安静再判断，平时按看群间隔看一眼；该不该说由决策模型定，说什么由对话模型写。"""
import io
import json
import threading
import time
import unittest
from datetime import timedelta
from unittest.mock import patch

from PIL import Image

import test_chat_summary as daily
from fake_llm import FakeLLM
from plugins.mention_chat import Plugin
from wxbot_framework import proactive as pro
from wxbot_framework.chat_tools import chat_tools
from wxbot_framework.dialogue import FAILED_LINES, SING_CRITERIA, checked_reply, sing_state, singable
from wxbot_framework.group_talk import GROUP_RULES, group_rules
from wxbot_framework.llm import LLMError, normalize_web_search
from wxbot_framework.room_behavior import BehaviorError, normalize_global_prompt, normalize_reply_limit, normalize_room_setting
from wxbot_framework.sdk import Message
from wxbot_framework.vision import catalog, vision_data_url

ROOM, CAT, ROBOT, OTHER = daily.ROOM, daily.CAT, daily.ROBOT, daily.OTHER


class FilterTests(unittest.TestCase):
    def test_global_prompt_is_empty_without_a_length_cap(self):
        self.assertEqual(normalize_global_prompt(None), "")
        self.assertEqual(normalize_global_prompt("  "), "")
        long = "词" * 5000
        self.assertEqual(normalize_global_prompt(long), long)
        with self.assertRaises(BehaviorError):
            normalize_global_prompt("坏\0词")

    def test_settings_default_and_validate(self):
        default = normalize_room_setting({}, [])
        self.assertFalse(default["unnamed_reply"])
        self.assertEqual((default["glance_minutes"], default["hourly_limit"], default["voice_threshold"]), (2, 3, 0.6))
        self.assertNotIn("voice_rate", default)
        self.assertEqual(normalize_room_setting({"voice_rate": 9}, [])["voice_threshold"], 0.4)
        self.assertEqual(normalize_room_setting({"voice_threshold": 0.7, "voice_rate": 1}, [])["voice_threshold"], 0.7)
        self.assertEqual(default["speak_threshold"], 0.5)
        self.assertEqual(default["sing_threshold"], 0.85)
        self.assertEqual(normalize_room_setting({"sing_threshold": 0.4}, [])["sing_threshold"], 0.4)
        self.assertEqual(normalize_room_setting({"speak_threshold": 0.8}, [])["speak_threshold"], 0.8)
        self.assertEqual(normalize_room_setting({"speak_threshold": 0}, [])["speak_threshold"], 0.0)
        self.assertNotIn("activity", default)
        self.assertTrue(normalize_room_setting({"activity": 4}, [])["unnamed_reply"])
        self.assertFalse(normalize_room_setting({"activity": 0}, [])["unnamed_reply"])
        self.assertTrue(normalize_room_setting({"proactive_enabled": True}, [])["unnamed_reply"])
        self.assertFalse(normalize_room_setting({"unnamed_reply": False, "activity": 9}, [])["unnamed_reply"])
        self.assertEqual(normalize_room_setting({"glance_minutes": 0, "hourly_limit": 0}, [])["hourly_limit"], 0)
        self.assertEqual(normalize_room_setting({"voice_threshold": 0.25}, [])["voice_threshold"], 0.25)
        self.assertTrue(default["deep_thinking"])
        self.assertFalse(normalize_room_setting({"deep_thinking": False}, [])["deep_thinking"])
        self.assertEqual(normalize_reply_limit(None), 600)
        self.assertEqual(normalize_reply_limit(8000), 8000)
        for bad in (0, 8001, True, 1.5, "600"):
            with self.assertRaises(BehaviorError):
                normalize_reply_limit(bad)
        for bad in ({"unnamed_reply": "yes"}, {"glance_minutes": 61}, {"hourly_limit": 31}, {"hourly_limit": True},
                    {"speak_threshold": 1.1}, {"speak_threshold": True},
                    {"voice_threshold": -0.1}, {"voice_threshold": True},
                    {"sing_threshold": 1.2}, {"sing_threshold": True}, {"deep_thinking": "yes"}):
            with self.subTest(bad=bad), self.assertRaises(BehaviorError):
                normalize_room_setting(bad, [])

    def test_human_line_waits_for_quiet_and_mentions_cancel_it(self):
        listener = pro.RoomListener()
        listener.heard(ROOM, now=0)
        self.assertIsNone(listener.take(ROOM, minutes=0, limit=3, last_id=1, quiet=True, now=5))
        self.assertEqual(listener.take(ROOM, minutes=0, limit=3, last_id=1, quiet=True, now=6), "hot")
        self.assertIsNone(listener.take(ROOM, minutes=0, limit=3, last_id=1, quiet=True, now=10))
        listener.heard(ROOM, now=20)
        listener.answer_started(ROOM)
        listener.answer_done(ROOM, 2)
        self.assertIsNone(listener.take(ROOM, minutes=0, limit=3, last_id=2, quiet=True, now=30))
        for moment in (40, 41, 42):
            listener.bot_spoke(ROOM, now=moment)
        listener.heard(ROOM, now=50)
        self.assertIsNone(listener.take(ROOM, minutes=0, limit=3, last_id=3, quiet=True, now=56))

    def test_failed_attempt_waits_before_trying_again(self):
        listener = pro.RoomListener()
        listener.heard(ROOM, now=0)
        listener.note_failed(ROOM, now=6)
        self.assertIsNone(listener.take(ROOM, minutes=2, limit=3, last_id=2, quiet=True, now=7))
        listener.heard(ROOM, now=20)
        self.assertIsNone(listener.take(ROOM, minutes=2, limit=3, last_id=2, quiet=True, now=30))
        self.assertEqual(listener.take(ROOM, minutes=0, limit=3, last_id=2, quiet=True,
                                       now=6 + pro.RETRY_SECONDS), "hot")

    def test_beat_needs_interval_new_quiet_lines_and_room_in_the_hourly_limit(self):
        listener = pro.RoomListener()
        take = lambda now, last_id=1, quiet=True, limit=1, minutes=2: listener.take(
            ROOM, minutes=minutes, limit=limit, last_id=last_id, quiet=quiet, now=now)
        self.assertIsNone(take(0))
        self.assertIsNone(take(119, last_id=2))
        self.assertIsNone(take(121))
        self.assertIsNone(take(121, last_id=2, quiet=False))
        self.assertIsNone(take(121, last_id=None))
        self.assertIsNone(take(121, last_id=2, minutes=0))
        self.assertEqual(take(121, last_id=2), "beat")
        listener.bot_spoke(ROOM, now=121)
        self.assertIsNone(take(300, last_id=3))
        self.assertEqual(take(300, last_id=3, limit=2), "beat")
        self.assertEqual(take(121 + pro.HOUR, last_id=4), "beat")

    def test_a_room_writing_in_the_background_is_not_asked_again_until_it_finishes(self):
        listener = pro.RoomListener()
        self.assertTrue(listener.speak_started(ROOM))
        self.assertFalse(listener.speak_started(ROOM))
        self.assertTrue(listener.speak_started("别的群"))
        listener.heard(ROOM, now=0)
        self.assertIsNone(listener.take(ROOM, minutes=0, limit=3, last_id=1, quiet=True, now=10))
        listener.speak_done(ROOM)
        # 写的时候有人说的那句没有被吞掉。
        self.assertEqual(listener.take(ROOM, minutes=0, limit=3, last_id=1, quiet=True, now=11), "hot")
        self.assertTrue(listener.speak_started(ROOM))

    def test_search_wording_replaces_both_lines_about_looking_things_up(self):
        self.assertEqual(group_rules(), GROUP_RULES)
        searching = group_rules(search=True)
        for plain in ("看不到实时数据", "也别说「刚查了」「我查一下」"):
            self.assertIn(plain, GROUP_RULES)
            self.assertNotIn(plain, searching)
        self.assertIn("实时的事要用联网搜索查了才知道", searching)
        self.assertIn("先用联网搜索查到再答", searching)
        self.assertIn("不编经历和数据", searching)
        # 其余的规矩一字不动。
        self.assertEqual(len(searching.splitlines()), len(GROUP_RULES.splitlines()))
        changed = [index for index, (old, new) in enumerate(zip(GROUP_RULES.splitlines(), searching.splitlines())) if old != new]
        self.assertEqual(len(changed), 2)

    def test_follow_up_ignores_the_hourly_limit(self):
        listener = pro.RoomListener()
        listener.bot_spoke(ROOM, now=0)
        for direct, expected in ((False, None), (True, "hot")):
            listener.heard(ROOM, now=10)
            self.assertEqual(listener.take(ROOM, minutes=0, limit=1, last_id=1 + direct, quiet=True, direct=direct, now=20),
                             expected)


class PluginTests(unittest.TestCase):
    setUp = daily.DailySummaryTests.setUp
    new_store = daily.DailySummaryTests.new_store
    message = daily.DailySummaryTests.message
    model = daily.DailySummaryTests.model

    def tearDown(self):
        plugin = getattr(self, "plugin", None)
        if plugin is not None:
            plugin.on_unload(self.ctx)
        daily.DailySummaryTests.tearDown(self)

    def start(self, unnamed=True, speak=1.0, decision=None, **setting):
        # 夹具默认停在北京时间午夜前一秒，往后拨时钟会触发每日清理。
        self.now = self.now.replace(hour=4)
        self.store.room_settings[ROOM] = {"unnamed_reply": unnamed, **setting}
        self.backend.capabilities = ("text.quote.send",)
        self.backend.send_quote_text = lambda room, original_id, text: self.backend.sent.append((room, text, original_id)) or True
        self.backend.send_at_text = lambda room, text, ids: self.backend.sent.append((room, text, ids)) or True
        catalog.clear()
        self.unnamed = "要不吃烧烤"
        self.named, self.spoken = [], []

        def chat(system, user, tools=(), **_kwargs):
            if "没人点名叫你" in str(user[-1]["content"]):
                self.spoken.append((system, user, [tool.name for tool in tools]))
                return self.unnamed
            self.named.append((system, user))
            return "这是回答。"

        self.ctx._llm = FakeLLM(chat=chat, decision=decision or {"fallback": {"speak": speak}})
        self.plugin = Plugin()
        self.plugin.on_load(self.ctx)

    def say(self, text, sequence, sender=CAT, **data):
        msg = self.message(text, sender=sender, sequence=sequence, data={"native_message_id": sequence, **data})
        self.store.record(msg)
        self.plugin.on_message(msg, self.ctx)
        return msg

    def at(self, text, sequence, sender=CAT):
        return self.say("@机器人\u2005" + text, sequence, sender=sender, at_members=(ROBOT,), is_at_self=True)

    def later(self, seconds=pro.QUIET_SECONDS + 1):
        return time.monotonic() + seconds

    def test_custom_global_prompt_is_the_chat_task(self):
        self.start(unnamed=False)
        self.store.global_prompt = "请用短句"
        self.at("在吗", 1)
        self.assertIn("请用短句", self.named[-1][0])
        self.assertNotIn("禁止聊政治", self.named[-1][0])

    def test_lyric_reply_is_sung_without_the_tag(self):
        self.start(unnamed=False, decision={"fallback": {"sing": 1}})

        class Speech:
            enabled = True
            sung = []

            def can_sing(self):
                return True

            def selected(self, room):
                from types import SimpleNamespace
                return SimpleNamespace(enabled=True), SimpleNamespace(id="voc_xeh3w54cqvnp")

            def sing(self, ctx, message, text, delivery_guard=None):
                self.sung.append(text)
                return True

        speech = Speech()
        self.ctx._speech = speech
        self.at("唱一句", 1)
        self.assertEqual(speech.sung, ["这是回答。"])
        self.assertFalse(any("[唱歌]" in str(item) for item in self.backend.sent))

    def test_sing_decision_reads_only_the_full_reply(self):
        lyric = "想把夜空唱给你听" * 6
        self.start(unnamed=False, decision={"enabled": True, "api_key": "decision-key"})

        def chat(system, user, tools=(), **_kwargs):
            return lyric

        self.ctx._llm.chat.side_effect = chat

        class Speech:
            enabled = True
            sung = []

            def can_sing(self):
                return True

            def selected(self, room):
                from types import SimpleNamespace
                return SimpleNamespace(enabled=True), SimpleNamespace(id="voc_xeh3w54cqvnp")

            def sing(self, ctx, message, text, delivery_guard=None):
                self.sung.append(text)
                return True

        self.ctx._speech = Speech()
        answer = io.BytesIO(json.dumps({"answers": {"sing": {"noul": 0.9}}}).encode())
        with patch("wxbot_framework.llm.urlopen", return_value=answer) as call:
            self.at("前面聊了很久的歌", 1)
        body = json.loads(call.call_args.args[0].data)
        self.assertEqual(body["questions"]["sing"]["criteria"]["true"], SING_CRITERIA[0])
        self.assertEqual(body["state"], sing_state(lyric))
        self.assertNotIn("transcript", body["state"])
        self.assertGreater(len(lyric), 40)
        self.assertTrue(singable(lyric))
        self.assertFalse(singable("看这个 https://example.com/a"))
        self.assertEqual(self.ctx._speech.sung, [lyric])

    def test_unnamed_reply_off_only_answers_mentions(self):
        self.start(unnamed=False)
        self.at("今晚吃什么", 1)
        self.say("那明天吃啥", 2)
        self.plugin._watch_once(now=self.later())
        self.plugin._watch_once(now=self.later(3600))
        self.assertEqual(self.spoken, [])
        self.assertEqual(self.backend.sent, [(ROOM, "这是回答。", 1)])

    def test_hot_conversation_gets_one_plain_line_after_quiet(self):
        self.start()
        self.store.replace_facts(ROOM, CAT, ("喜欢火锅",), 0)
        self.at("今晚吃什么", 1)
        self.say("那明天吃啥", 2)
        self.plugin._watch_once(now=self.later(1))
        self.assertEqual(self.spoken, [])
        self.plugin._watch_once(now=self.later())
        self.assertEqual(self.backend.sent[-1], (ROOM, "要不吃烧烤"))
        system, turns, tools = self.spoken[0]
        self.assertNotIn("禁止聊政治", system)
        self.assertEqual([item["role"] for item in turns], ["user"])
        self.assertEqual([line.split("：", 1)[1] for line in turns[0]["content"].split("\n\n【", 1)[0].splitlines()],
                         ["@你 今晚吃什么", "这是回答。", "那明天吃啥"])
        self.assertIn("喜欢火锅", system)
        self.assertIn("search_history", tools)
        self.assertNotIn("view_image", tools)
        self.assertNotIn("web_search", tools)
        self.assertFalse(any("id=" in item["content"] for item in turns))
        self.assertEqual(self.store.recent_room_lines(ROOM, 60, 5)[-1]["text"], "要不吃烧烤")
        self.plugin._watch_once(now=self.later(10))
        self.assertEqual(len(self.spoken), 1)

    def test_decision_no_keeps_the_bot_quiet(self):
        self.start(speak=0.0)
        self.at("今晚吃什么", 1)
        self.say("那明天吃啥", 2)
        self.plugin._watch_once(now=self.later())
        self.assertEqual(self.spoken, [])
        self.assertEqual(len(self.backend.sent), 1)

    def test_room_speak_threshold_decides_the_same_probability(self):
        self.start(speak_threshold=0.8, decision={"enabled": True, "api_key": "decision-key"})
        self.at("今晚吃什么", 1)
        self.say("那明天吃啥", 2)
        answer = io.BytesIO(json.dumps({"answers": {"speak": {"score": 1.8}}}).encode())
        with patch("wxbot_framework.llm.urlopen", return_value=answer):
            self.plugin._watch_once(now=self.later())
        self.assertEqual(self.spoken, [])
        self.store.room_settings[ROOM]["speak_threshold"] = 0.5
        self.say("那你再说一次", 3)
        again = io.BytesIO(json.dumps({"answers": {"speak": {"score": 1.8}}}).encode())
        with patch("wxbot_framework.llm.urlopen", return_value=again):
            self.plugin._watch_once(now=self.later(20))
        self.assertEqual(len(self.spoken), 1)

    def test_mention_cancels_the_pending_hot_check(self):
        self.start()
        self.at("今晚吃什么", 1)
        self.say("那明天吃啥", 2)
        self.at("你说呢", 3)
        self.plugin._watch_once(now=self.later())
        self.assertEqual(self.spoken, [])
        self.assertEqual(len(self.named), 2)

    def test_decision_model_sees_the_trigger_and_chat(self):
        self.start(decision={"enabled": True, "api_key": "decision-key"})
        self.at("今晚吃什么", 1)
        self.say("那明天吃啥", 2)
        answer = io.BytesIO(json.dumps({"answers": {"speak": {"score": 0}}}).encode())
        with patch("wxbot_framework.llm.urlopen", return_value=answer) as call:
            self.plugin._watch_once(now=self.later())
        state = json.loads(call.call_args.args[0].data)["state"]
        self.assertEqual(state["trigger"], "有人刚说完")
        self.assertEqual(state["transcript"][-1]["text"], "那明天吃啥")
        self.assertTrue(state["transcript"][-1]["current"])
        self.assertFalse(any(row["current"] for row in state["transcript"][:-1]))
        self.assertIsInstance(state["names"], list)
        body = json.loads(call.call_args.args[0].data)
        self.assertEqual(body["questions"]["speak"]["type"], "score")
        self.assertEqual(body["questions"]["speak"]["criteria"], list(pro.SPEAK_LEVELS))
        self.assertEqual(body["questions"]["speak"]["instructions"], pro.SPEAK_QUESTION)
        posted = json.dumps(body["questions"], ensure_ascii=False)
        self.assertNotIn("活跃", posted)
        self.assertNotIn("门槛", posted)
        self.assertNotIn("threshold", json.dumps(body))
        self.assertEqual(self.spoken, [])

    def test_beat_runs_on_its_interval_and_respects_the_hourly_limit(self):
        self.start(glance_minutes=2, hourly_limit=1)
        self.unnamed = "我推荐香山"

        def line(text, sequence, sender=CAT):
            self.store.record(self.message(text, sender=sender, sequence=sequence))
            self.now += timedelta(seconds=10)

        line("我们周末去爬山吧", 1)
        self.plugin._watch_once(now=1000)
        line("好啊去哪座山", 2, sender=OTHER)
        self.plugin._watch_once(now=1100)
        self.assertEqual(self.spoken, [])
        self.plugin._watch_once(now=1121)
        self.assertEqual(self.backend.sent, [(ROOM, "我推荐香山")])
        self.assertIn("：好啊去哪座山\n\n【现在是", self.spoken[0][1][-1]["content"])
        line("香山人多吗", 3)
        self.plugin._watch_once(now=1300)
        self.assertEqual(len(self.spoken), 1)
        line("那早点出发", 4)
        self.plugin._watch_once(now=1121 + pro.HOUR)
        self.assertEqual(len(self.spoken), 2)

    def test_beat_waits_for_quiet_and_is_off_at_zero_minutes(self):
        self.start(glance_minutes=2)
        self.store.record(self.message("我们周末去爬山吧", sequence=1))
        self.plugin._watch_once(now=1000)
        self.store.record(self.message("好啊去哪座山", sender=OTHER, sequence=2))
        self.plugin._watch_once(now=1200)
        self.assertEqual(self.spoken, [])
        self.now += timedelta(seconds=10)
        self.store.room_settings[ROOM]["glance_minutes"] = 0
        self.plugin._watch_once(now=1400)
        self.assertEqual(self.spoken, [])
        self.store.room_settings[ROOM]["glance_minutes"] = 2
        self.plugin._watch_once(now=1500)
        self.assertEqual(len(self.spoken), 1)

    def test_failed_or_blank_unnamed_reply_sends_nothing(self):
        self.start(glance_minutes=1)
        self.store.record(self.message("我们周末去爬山吧", sequence=1))
        self.now += timedelta(seconds=10)
        self.plugin._watch_once(now=1000)
        replies = iter(("  ", LLMError("模拟超时")))

        def chat(*_args, **_kwargs):
            reply = next(replies)
            if isinstance(reply, Exception):
                raise reply
            return reply

        self.ctx._llm.chat.side_effect = chat
        self.store.record(self.message("第二句", sequence=2))
        self.now += timedelta(seconds=10)
        self.plugin._watch_once(now=1200)
        self.assertEqual(self.ctx._llm.chat.call_count, 1)
        self.store.record(self.message("第三句", sequence=3))
        self.now += timedelta(seconds=10)
        self.plugin._watch_once(now=1300)
        self.assertEqual(self.ctx._llm.chat.call_count, 1)
        self.plugin._watch_once(now=1200 + pro.RETRY_SECONDS)
        self.assertEqual(self.ctx._llm.chat.call_count, 2)
        self.assertEqual(self.backend.sent, [])

    def test_lookup_tools_read_this_room_only(self):
        self.start(unnamed=False)
        for sequence, (text, room) in enumerate((("周末去爬山", ROOM), ("100%_爬山", ROOM), ("别的群爬山", daily.OTHER_ROOM),
                                                  ("今天吃面", ROOM)), start=1):
            self.store.record(self.message(text, room=room, sequence=sequence))
        tools = {tool.name: tool for tool in chat_tools(self.ctx.llm, self.store, ROOM, speakers={"小猫": CAT})}
        self.assertNotIn("lookup_memory", tools)
        self.assertNotIn("lookup_diary", tools)
        found = tools["search_history"].run({"keyword": "爬山", "days": 3})
        self.assertEqual([line.split("：", 1)[1] for line in found.splitlines()], ["周末去爬山", "100%_爬山"])
        self.assertEqual(tools["search_history"].run({"keyword": "%_"}).split("：", 1)[1], "100%_爬山")
        self.assertEqual(tools["search_history"].run({"keyword": "火车"}), "更早的记录里没有，按眼前的聊天直接回")

    def test_quoting_a_bot_line_gets_a_reply(self):
        self.start(unnamed=False)
        self.at("今晚吃什么", 1)
        quoted = Message("真的假的", ROOM, sender_id=OTHER, is_group=True, session_id="test", sequence=2, type=49,
                         data={"app_type": 57, "quoted_message": {"author": "机器人", "kind": "text", "text": "这是回答。",
                                                                  "available": True, "truncated": False}})
        self.store.record(quoted)
        self.plugin.on_message(quoted, self.ctx)
        # 引用消息本身不能再被原生引用，回复改为艾特对方。
        self.assertEqual(self.backend.sent[-1][2], (OTHER,))
        self.assertTrue(self.backend.sent[-1][1].endswith("这是回答。"))
        self.assertEqual(len(self.backend.sent), 2)

    def test_quoting_the_bot_by_sender_replies_even_when_the_original_is_voice(self):
        self.start(unnamed=False)
        voice = Message("你刚才说的啥", ROOM, sender_id=OTHER, is_group=True, session_id="test", sequence=1, type=49,
                        data={"app_type": 57, "quoted_sender_id": ROBOT,
                              "quoted_message": {"author": "机器人", "kind": "voice", "text": "[语音]",
                                                 "available": True, "truncated": False}})
        self.store.record(voice)
        self.plugin.on_message(voice, self.ctx)
        self.assertEqual(len(self.backend.sent), 1)
        someone = Message("你刚才说的啥", ROOM, sender_id=CAT, is_group=True, session_id="test", sequence=2, type=49,
                          data={"app_type": 57, "quoted_sender_id": OTHER,
                                "quoted_message": {"author": "别人", "kind": "voice", "text": "[语音]",
                                                   "available": True, "truncated": False}})
        self.store.record(someone)
        self.plugin.on_message(someone, self.ctx)
        self.assertEqual(len(self.backend.sent), 1)

    def test_model_error_gets_a_short_apology(self):
        self.start(unnamed=False)
        self.ctx._llm.chat.side_effect = LLMError("大模型接口 HTTP 401；请核对密钥、余额和模型配置", status=401)
        self.at("在吗", 1)
        self.assertIn(self.backend.sent[-1][1], FAILED_LINES)

    def _png(self, name, color):
        path = self.root / name
        Image.new("RGB", (4, 4), color).save(path)
        return path

    def _picture(self, path, sender=CAT, identifier="88", status="ready", sequence=1):
        message = Message("", ROOM, sender_id=sender, is_group=True, session_id="test",
            sequence=sequence, type=3, data={"image_status": status, "image_path": str(path),
                                             "native_message_id": identifier})
        self.store.record(message)
        self.plugin.on_message(message, self.ctx)
        return message

    def _look(self):
        """记下请求里附上的图片。路径和编号不应出现在正文里。"""
        self.looked, self.systems, self.payloads = [], [], []

        def urls(user):
            found = []
            if not isinstance(user, list):
                return found
            for item in user:
                content = item.get("content")
                if not isinstance(content, list):
                    continue
                for part in content:
                    if isinstance(part, dict) and part.get("type") == "image_url":
                        found.append(part["image_url"]["url"])
            return found

        def chat(system, user, tools=(), image=None, **_kwargs):
            self.payloads.append(user)
            self.systems.append(system)
            self.tools = {tool.name: tool for tool in tools}
            self.looked.extend(urls(user))
            if image is not None:
                self.looked.append(image)
            return "看到了。"

        self.ctx._llm.chat.side_effect = chat

    def _flat(self, payload):
        lines = []
        for item in payload:
            content = item["content"]
            if isinstance(content, list):
                lines.extend(part.get("text", "") for part in content if isinstance(part, dict))
            else:
                lines.append(content)
        return "\n".join(lines)

    def test_image_lines_are_attached_without_paths(self):
        self.start(unnamed=False)
        self._look()
        red, blue = self._png("red.png", "red"), self._png("blue.png", "blue")
        self._picture(blue, sender=OTHER, identifier="81", sequence=1)
        self.at("看别人的图", 2)
        self.assertIn(vision_data_url(blue), self.looked)
        self.assertNotIn(str(blue), self._flat(self.payloads[-1]))
        self._picture(red, status="failed", identifier="82", sequence=3)
        self.at("失败的图", 4)
        joined = self._flat(self.payloads[-1])
        self.assertNotIn(vision_data_url(red), self.looked)
        self.assertNotIn("id=", joined)
        self.assertNotIn(str(red), joined)
        self._picture(red, identifier="83", sequence=5)
        self.at("这是什么", 6)
        self.assertIn(vision_data_url(red), self.looked)
        self.assertNotIn("view_image", self.tools)

    def test_answered_image_is_not_uploaded_again_unless_quoted(self):
        self.start(unnamed=False)
        self._look()
        old, fresh = self._png("old.png", "red"), self._png("new.png", "blue")
        self._picture(old, identifier="81", sequence=1)
        self.at("先看这张", 2)
        self.assertIn(vision_data_url(old), self.looked)
        self.looked.clear()
        self.at("然后呢", 3)
        self.assertEqual(self.looked, [])
        self.assertIn("[图片]", self._flat(self.payloads[-1]))
        self.assertNotIn(vision_data_url(old), self._flat(self.payloads[-1]))
        self._picture(fresh, identifier="82", sequence=4)
        self.at("新的呢", 5)
        self.assertIn(vision_data_url(fresh), self.looked)
        self.assertNotIn(vision_data_url(old), self.looked)
        self.looked.clear()
        asked = Message("再看旧的", ROOM, sender_id=CAT, is_group=True, session_id="test", sequence=6, type=49,
                        data={"app_type": 57, "is_at_self": True, "at_members": (ROBOT,), "quoted_message_id": "81",
                              "quoted_message": {"author": "小猫", "kind": "image", "text": "[图片]",
                                                 "available": True, "truncated": False}})
        self.store.record(asked)
        self.plugin.on_message(asked, self.ctx)
        self.assertIn(vision_data_url(old), self.looked)
        self.assertNotIn(vision_data_url(fresh), self.looked)

    def test_quoted_image_is_attached_and_a_missing_quote_adds_none(self):
        self.start(unnamed=False)
        self._look()
        red, blue = self._png("red.png", "red"), self._png("blue.png", "blue")
        self._picture(red, identifier="83", sequence=1)
        self._picture(blue, sender=OTHER, identifier="81", sequence=2)
        quiet = Message("看看", ROOM, sender_id=CAT, is_group=True, session_id="test", sequence=9, type=49,
                        data={"app_type": 57, "quoted_message_id": "81",
                              "quoted_message": {"author": "别人", "kind": "image", "text": "[图片]",
                                                 "available": True, "truncated": False}})
        self.store.record(quiet)
        self.plugin.on_message(quiet, self.ctx)
        self.assertEqual(self.looked, [])
        asked = Message("看看", ROOM, sender_id=CAT, is_group=True, session_id="test", sequence=10, type=49,
                        data={"app_type": 57, "is_at_self": True, "at_members": (ROBOT,), "quoted_message_id": "81",
                              "quoted_message": {"author": "别人", "kind": "image", "text": "[图片]",
                                                 "available": True, "truncated": False}})
        self.store.record(asked)
        self.plugin.on_message(asked, self.ctx)
        self.assertNotIn("引用了一张图片", self._flat(self.payloads[-1]))
        self.assertIn(vision_data_url(blue), self.looked)
        missing = Message("再看", ROOM, sender_id=CAT, is_group=True, session_id="test", sequence=11, type=49,
                          data={"app_type": 57, "is_at_self": True, "at_members": (ROBOT,), "quoted_message_id": "404",
                                "quoted_message": {"author": "别人", "kind": "image", "text": "[图片]",
                                                   "available": True, "truncated": False}})
        self.store.record(missing)
        self.plugin.on_message(missing, self.ctx)
        self.assertNotIn("404", self._flat(self.payloads[-1]))

    def test_quoted_image_waits_until_the_download_is_ready(self):
        from wxbot_framework.image_receiver import _track_download
        self.start(unnamed=False)
        self._look()
        red = self._png("late.png", "red")
        _track_download("91", True)

        def finish():
            time.sleep(0.15)
            self._picture(red, identifier="91", sequence=1)
            _track_download("91", False)

        threading.Thread(target=finish, daemon=True).start()
        asked = Message("看看", ROOM, sender_id=CAT, is_group=True, session_id="test", sequence=2, type=49,
                        data={"app_type": 57, "is_at_self": True, "at_members": (ROBOT,), "quoted_message_id": "91",
                              "quoted_message": {"author": "小猫", "kind": "image", "text": "[图片]",
                                                 "available": True, "truncated": False}})
        self.store.record(asked)
        self.plugin.on_message(asked, self.ctx)
        deadline = time.perf_counter() + 2
        while time.perf_counter() < deadline and not self.looked:
            time.sleep(0.05)
        self.assertIn(vision_data_url(red), self.looked)

    def bare(self, sequence, sender=CAT, text="@机器人\u2005"):
        return self.message(text, sender=sender, sequence=sequence,
                            data={"native_message_id": sequence, "at_members": (ROBOT,), "is_at_self": True})

    def plain(self, text, sequence, sender=CAT):
        return self.message(text, sender=sender, sequence=sequence, data={"native_message_id": sequence})

    def test_a_bare_call_is_answered_together_with_the_line_that_follows(self):
        self.start()
        self.plugin.bare_wait = 5
        call, follow = self.bare(1), self.plain("今晚吃什么", 2)
        self.store.record(call)
        timer = threading.Timer(0.3, self.store.record, args=(follow,))
        timer.start()
        began = time.monotonic()
        self.plugin.on_message(call, self.ctx)
        timer.join()
        # 等到后一句就回，不用等满。
        self.assertLess(time.monotonic() - began, 3)
        self.plugin.on_message(follow, self.ctx)
        # 只回一次，回的和引用的都是后面那句。
        self.assertEqual(self.backend.sent, [(ROOM, "这是回答。", 2)])
        self.assertEqual(len(self.named), 1)
        self.assertIn("今晚吃什么", self.named[0][1][-1]["content"])
        rows = self.store.recent_room_lines(ROOM, 600, 10)
        self.assertEqual([row["text"] for row in rows][-2:], ["今晚吃什么", "这是回答。"])
        self.assertEqual(rows[-1]["reply_sender"], CAT)
        # 后面那句已经回过，安静之后不再当成没点名的话去接。
        self.plugin._watch_once(now=self.later())
        self.assertEqual(self.spoken, [])
        self.assertEqual(len(self.backend.sent), 1)

    def test_a_bare_call_with_nothing_after_it_is_answered_after_a_short_wait(self):
        self.start(unnamed=False)
        self.plugin.bare_wait = 0.3
        began = time.monotonic()
        call = self.bare(1)
        self.store.record(call)
        self.plugin.on_message(call, self.ctx)
        self.assertGreaterEqual(time.monotonic() - began, 0.3)
        self.assertEqual(self.backend.sent, [(ROOM, "这是回答。", 1)])

    def test_a_call_with_words_or_a_wait_of_zero_is_answered_at_once(self):
        self.start(unnamed=False)
        self.plugin.bare_wait = 30
        self.at("今晚吃什么", 1)
        self.assertEqual(self.backend.sent, [(ROOM, "这是回答。", 1)])
        self.plugin.bare_wait = 0
        call = self.bare(2)
        self.store.record(call)
        self.plugin.on_message(call, self.ctx)
        self.assertEqual(self.backend.sent[-1], (ROOM, "这是回答。", 2))

    def test_a_bare_call_that_waited_in_the_queue_does_not_wait_again(self):
        self.start(unnamed=False)
        self.plugin.bare_wait = 30
        call = Message("@机器人\u2005", ROOM, sender_id=CAT, is_group=True, session_id="test", sequence=1,
                       received_at=time.monotonic() - 60,
                       data={"native_message_id": 1, "at_members": (ROBOT,), "is_at_self": True})
        self.store.record(call)
        self.plugin.on_message(call, self.ctx)
        self.assertEqual(self.backend.sent, [(ROOM, "这是回答。", 1)])

    def test_lines_that_do_not_finish_the_call_are_not_merged(self):
        cases = (("@别人\u2005 你看这个", {}), ("/帮助", {}), ("看这张", {"quote": "别人「原话」"}), ("", {"kind": "image"}))
        for index, (text, extra) in enumerate(cases):
            with self.subTest(text=text, extra=extra):
                self.start(unnamed=False)
                self.plugin.bare_wait = 30
                self.assertFalse(self.plugin._completes_call({"text": text, "kind": "text", "quote": "", **extra}))
                self.plugin.on_unload(self.ctx)
        self.start(unnamed=False)
        self.assertTrue(self.plugin._completes_call({"text": "今晚吃什么", "kind": "text", "quote": ""}))
        # 别人插的话不算。等的是叫机器人的这个人。
        self.plugin.bare_wait = 0.3
        call = self.bare(1)
        self.store.record(call)
        self.store.record(self.plain("我也想知道", 2, sender=OTHER))
        self.plugin.on_message(call, self.ctx)
        self.assertEqual(self.backend.sent, [(ROOM, "这是回答。", 1)])
        # 接着发的是对别人说的话：不并，直接回那声。
        self.plugin.bare_wait = 30
        again = self.bare(3)
        self.store.record(again)
        self.store.record(self.plain("@别人\u2005 你看这个", 4))
        self.plugin.on_message(again, self.ctx)
        self.assertEqual(self.backend.sent[-1], (ROOM, "这是回答。", 3))

    def test_calling_twice_in_a_row_still_gets_one_answer(self):
        self.start(unnamed=False)
        self.plugin.bare_wait = 5
        call, second = self.bare(1), self.bare(2, text="@机器人\u2005今晚吃什么")
        self.store.record(call)
        timer = threading.Timer(0.2, self.store.record, args=(second,))
        timer.start()
        self.plugin.on_message(call, self.ctx)
        timer.join()
        self.assertEqual(self.backend.sent, [])
        self.plugin.on_message(second, self.ctx)
        self.assertEqual(self.backend.sent, [(ROOM, "这是回答。", 2)])

    def test_what_counts_as_a_bare_call(self):
        self.start(unnamed=False)
        self.store.room_settings[ROOM]["aliases"] = ["小助手"]
        for text, bare in (("@机器人\u2005", True), ("@机器人\u2005 ？", True), ("@机器人\u2005😂", True),
                           ("小助手", True), ("小助手！", True), ("@机器人\u2005在吗", False),
                           ("小助手今晚吃什么", False), ("@机器人\u2005 1", False)):
            with self.subTest(text=text):
                self.assertEqual(self.plugin._bare_call(self.bare(1, text=text)), bare)
        quoted = Message("@机器人\u2005", ROOM, sender_id=CAT, is_group=True, session_id="test", sequence=1, type=49)
        self.assertFalse(self.plugin._bare_call(quoted))
        from plugins.mention_chat import BARE_CALL_SECONDS, _bare_seconds
        for options, seconds in (({}, BARE_CALL_SECONDS), ({"bare_call_seconds": 0}, 0), ({"bare_call_seconds": 1.5}, 1.5),
                                 ({"bare_call_seconds": 11}, BARE_CALL_SECONDS), ({"bare_call_seconds": True}, BARE_CALL_SECONDS),
                                 ({"bare_call_seconds": "3"}, BARE_CALL_SECONDS), (None, BARE_CALL_SECONDS)):
            with self.subTest(options=options):
                self.assertEqual(_bare_seconds(options), seconds)

    def test_rules_about_looking_things_up_follow_the_search_tool(self):
        self.start()
        self.at("今晚吃什么", 1)
        self.assertIn(GROUP_RULES, self.named[-1][0])
        self.ctx._llm.web_search = normalize_web_search({"enabled": True, "provider": "doubao"})
        self.at("明天天气怎么样", 2)
        system = self.named[-1][0]
        self.assertIn(group_rules(search=True), system)
        self.assertNotIn("看不到实时数据", system)
        self.assertNotIn("也别说「刚查了」「我查一下」", system)
        self.assertIn("先用联网搜索查到再答", system)
        # 接着跟机器人说的话带着搜索工具，规矩也跟着换。
        self.say("那后天呢", 3)
        self.plugin._watch_once(now=self.later())
        system, _, tools = self.spoken[-1]
        self.assertIn("web_search", tools)
        self.assertIn(group_rules(search=True), system)

    def test_memory_is_looked_up_by_the_current_line_first(self):
        self.start(unnamed=False)
        for index in range(6):
            self.store.record(self.plain(f"前面的闲聊第{index}句", 10 + index, sender=OTHER))
        with patch("plugins.mention_chat.background_text", return_value="") as recall:
            self.at("上次说的火锅店叫什么", 30)
            query = recall.call_args.args[3]
            self.assertEqual(query.split("\n")[0], "上次说的火锅店叫什么")
            self.assertEqual(query.split("\n")[1], "前面的闲聊第5句")
            self.assertEqual(recall.call_args.args[2], [CAT])
            # 问到别人时，那个人的名字留在检索词里。
            self.say("@机器人\u2005@别人\u2005 爱吃什么", 31, at_members=(ROBOT, OTHER), is_at_self=True)
            self.assertEqual(recall.call_args.args[3].split("\n")[0], "@别人 爱吃什么")

    def test_background_replies_leave_the_watch_free_and_one_room_writes_one_line_at_a_time(self):
        self.start()
        self.at("今晚吃什么", 1)
        self.say("那明天吃啥", 2)
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def chat(system, user, tools=(), **_kwargs):
            self.spoken.append((system, user, [tool.name for tool in tools]))
            entered.set()
            release.wait(10)
            return "要不吃烧烤"

        self.ctx._llm.chat.side_effect = chat
        began = time.monotonic()
        self.plugin._watch_once(now=self.later(), background=True)
        self.assertLess(time.monotonic() - began, 1)
        self.assertTrue(entered.wait(3))
        # 这句还在写，群里又有人说话：不再起第二句。
        self.say("有人吗", 3)
        self.plugin._watch_once(now=self.later(20), background=True)
        time.sleep(0.2)
        self.assertEqual(len(self.spoken), 1)
        release.set()
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and self.backend.sent[-1] != (ROOM, "要不吃烧烤"):
            time.sleep(0.02)
        self.assertEqual(self.backend.sent[-1], (ROOM, "要不吃烧烤"))
        # 写完之后，刚才那句新的再轮到判断。
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and len(self.spoken) < 2:
            self.plugin._watch_once(now=self.later(40), background=True)
            time.sleep(0.05)
        self.assertEqual(len(self.spoken), 2)
        self.assertIn("有人吗", self.spoken[1][1][-1]["content"])


class ReplyLimitTests(unittest.TestCase):
    def test_reply_is_sent_as_written_up_to_the_limit(self):
        with self.assertRaises(LLMError):
            checked_reply("  ", 600)
        self.assertEqual(checked_reply("今晚吃火锅", 600), "今晚吃火锅")
        self.assertEqual(checked_reply("字" * 20, 10), "字" * 10)
