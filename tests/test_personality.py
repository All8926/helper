"""群人格持久性、统一风格、真实艾特与群聊流水及取消竞态。"""
import json
import sys
import time
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock, patch

import test_chat_summary as daily
from fake_llm import FakeLLM
from plugins.mention_chat import Plugin as ChatPlugin
from plugins.personality import Plugin as PersonalityPlugin
from plugins.idiom_chain import Plugin as IdiomPlugin
from wxbot_framework.dialogue import FAILED_LINES, Dialogue
from wxbot_framework.group_talk import GROUP_RULES
from wxbot_framework.members import MemberError, SnapshotExpired
from wxbot_framework.mentions import parse_at_members, strip_at_labels
from wxbot_framework.personality import PersonalityExpired, PersonalityState, prepare_switch, game_reply
from wxbot_framework.runtime import BotApplication
from wxbot_framework.sdk import Message
from wxbot_framework.text import TextRouter, own_group_command

ROOM, CAT, ROBOT, OTHER_ROOM, OTHER = daily.ROOM, daily.CAT, daily.ROBOT, daily.OTHER_ROOM, daily.OTHER


def dialogue_args(mock):
    """档案会在回复后再调一次模型，核对时要找到带对话轮次的那一次。"""
    for item in reversed(mock.call_args_list):
        if len(item.args) > 1 and isinstance(item.args[1], list):
            return item.args[:2]
    raise AssertionError("没有把群聊流水交给模型")


class PersonalityTests(unittest.TestCase):
    def setUp(self):
        daily.DailySummaryTests.setUp(self)
        self.store.apply_personalities([
            {"name": name, "prompt": "说话短。", "previous": name}
            for name in ("嘴臭", "卑微", "夸夸")
        ])

    tearDown = daily.DailySummaryTests.tearDown
    new_store = daily.DailySummaryTests.new_store
    message = daily.DailySummaryTests.message
    model = daily.DailySummaryTests.model
    snapshot = daily.DailySummaryTests.snapshot

    def chat(self, text="你怎么看？", *, sequence=100, sender=CAT, at_members=(ROBOT,), **kwargs):
        msg = self.message("@机器人\u2005" + text, sequence=sequence, sender=sender,
                           data={"at_members": at_members, "is_at_self": True,
                                 "native_message_id": sequence, **kwargs})
        self.store.record(msg)
        return msg

    def test_only_the_style_paragraph_reaches_the_model_and_old_card_fields_are_kept(self):
        old = {"system_prompt": "旧系统提示", "post_history": "旧后置", "greeting": "旧开场白",
               "world_book": [{"keys": [], "content": "旧世界书", "constant": True, "enabled": True}]}
        self.store.apply_personalities([{"name": "嘴臭", "prompt": "说话短。", "previous": "嘴臭", **old}])
        self.setup_chat()
        self.store.set_personality(ROOM, "嘴臭")
        self.plugin = ChatPlugin()
        self.plugin.on_load(self.ctx)
        self.addCleanup(self.plugin.on_unload, self.ctx)
        self.plugin.on_message(self.chat(), self.ctx)
        system, _turns = dialogue_args(self.ctx._llm.chat)
        self.assertTrue(system.startswith("说话短。"))
        for text in ("旧系统提示", "旧后置", "旧开场白", "旧世界书"):
            self.assertNotIn(text, system)
        self.assertEqual({key: self.store.personalities[0][key] for key in old}, old)

    def setup_chat(self, provider=None):
        self.backend.capabilities = ("text.quote.send",)
        self.backend.send_quote_text = lambda room, original_id, text: self.backend.sent.append((room, text, original_id)) or True
        self.backend.send_at_text = lambda room, text, ids: self.backend.sent.append((room, text, ids)) or True
        self.ctx._llm = FakeLLM(chat=provider or Mock(return_value="这是回答。"))
        plugin = ChatPlugin()
        plugin.on_load(self.ctx)
        return plugin

    def test_personality_voice_follows_the_library_and_blank_keeps_the_current_one(self):
        self.store.apply_voice_library([{"name": "瑶音", "voice_id": "a" * 32},
                                        {"name": "别的", "voice_id": "b" * 32}])
        self.store.apply_personalities([
            {"name": "瑶", "prompt": "软。", "voice": "瑶音", "previous": "瑶"},
            {"name": "嘴臭", "prompt": "说话短。", "previous": "嘴臭"},
        ])
        self.store.set_voice(ROOM, "b" * 32, "别的", enabled=False)
        self.store.set_personality(ROOM, "瑶")
        quiet = self.store.voice_selection(ROOM)
        self.assertFalse(quiet.enabled)
        self.assertEqual(quiet.voice_id, "a" * 32)
        self.store.set_voice(ROOM, "b" * 32, "别的")
        self.store.set_personality(ROOM, "嘴臭")
        self.assertEqual(self.store.voice_selection(ROOM).voice_id, "b" * 32)
        self.store.set_personality(ROOM, "瑶")
        self.assertEqual(self.store.voice_selection(ROOM).voice_id, "a" * 32)
        self.assertTrue(self.store.voice_selection(ROOM).enabled)
        prepare_switch(self.message("/切换人格 取消"), self.store)
        self.assertEqual(self.store.voice_selection(ROOM).voice_id, "a" * 32)

    def test_closed_personality_stays_selected_but_leaves_commands_and_replies(self):
        from wxbot_framework.room_behavior import BehaviorError
        self.store.set_personality(ROOM, "嘴臭")
        with self.assertRaises(BehaviorError):
            self.store.apply_personalities([
                {"name": "嘴臭", "prompt": "说话短。", "enabled": "no", "previous": "嘴臭"}])
        self.store.apply_personalities([
            {"name": "嘴臭", "prompt": "说话短。", "enabled": False, "previous": "嘴臭"},
            {"name": "夸夸", "prompt": "夸。", "previous": "夸夸"},
        ])
        self.assertEqual(self.store.personality(ROOM).name, "嘴臭")
        self.assertNotIn("嘴臭", self.store.prompts())
        blocked = prepare_switch(self.message("/切换人格 嘴臭"), self.store)
        self.assertEqual(blocked.data["personality_error"], "「嘴臭」已关闭，不能用指令切换。")
        self.assertEqual(self.store.personality(ROOM).name, "嘴臭")
        usage = prepare_switch(self.message("/切换人格"), self.store)
        self.assertIn("夸夸", usage.data["personality_error"])
        self.assertNotIn("嘴臭", usage.data["personality_error"])
        provider = Mock(return_value="回答")
        self.ctx._llm = Mock(chat=provider)
        self.ctx.llm_for(self.message("问题")).chat("只回眼前这个人", "输入")
        self.assertNotIn("说话短", provider.call_args.args[0])
        self.assertIn("只回眼前这个人", provider.call_args.args[0])
        self.store.apply_personalities([
            {"name": "嘴臭", "prompt": "说话短。", "enabled": True, "previous": "嘴臭"},
            {"name": "夸夸", "prompt": "夸。", "previous": "夸夸"},
        ])
        self.ctx.llm_for(self.message("问题")).chat("只回眼前这个人", "输入")
        self.assertTrue(provider.call_args.args[0].startswith("说话短"))

    def test_closed_library_voice_is_not_applied_when_switching_personality(self):
        self.store.apply_voice_library([{"name": "瑶音", "voice_id": "a" * 32, "enabled": False}])
        self.store.apply_personalities([
            {"name": "瑶", "prompt": "软。", "voice": "瑶音", "previous": "瑶"},
        ])
        self.store.set_voice(ROOM, "b" * 32, "别的")
        prepared = prepare_switch(self.message("/切换人格 瑶"), self.store)
        plugin = PersonalityPlugin()
        plugin.on_load(self.ctx)
        plugin.on_message(prepared, self.ctx)
        self.assertEqual(self.store.voice_selection(ROOM).voice_id, "b" * 32)
        self.assertEqual(self.backend.sent[-1][1], "已切换：瑶。")

    def test_personality_persists_and_isolated_from_other_groups_accounts_and_clear(self):
        state = self.store.set_personality(ROOM, "嘴臭")
        self.assertEqual(self.store.personality(OTHER_ROOM).name, "默认")
        self.assertEqual(self.new_store("wxid_second_robot").personality(ROOM).name, "默认")
        self.store.clear(ROOM)
        self.now += timedelta(seconds=1)
        self.store.rollover()
        self.assertEqual(self.store.personality(ROOM), state)
        self.assertEqual(self.new_store().personality(ROOM), state)

    def test_same_selection_keeps_generation_unknown_name_does_not_change_it(self):
        state = self.store.set_personality(ROOM, "卑微")
        self.assertEqual(self.store.set_personality(ROOM, "卑微"), state)
        with self.assertRaises(MemberError):
            self.store.set_personality(ROOM, "不存在")
        self.assertEqual(self.store.personality(ROOM), state)
        self.assertGreater(self.store.set_personality(ROOM, "夸夸").generation, state.generation)

    def test_cancel_removes_style_persists_and_keeps_records_and_other_groups(self):
        initial = self.store.personality(ROOM)
        repeated = prepare_switch(self.message("/切换人格 取消"), self.store)
        self.assertEqual(repeated.data["personality_switch"], initial)
        self.store.record(self.message("今天写了文档", sequence=1))
        old = self.store.set_personality(ROOM, "嘴臭")
        other = self.store.set_personality(OTHER_ROOM, "夸夸")
        prepared = prepare_switch(self.message("/切换人格 取消"), self.store)
        state = prepared.data["personality_switch"]
        self.assertEqual(state.name, "默认")
        self.assertGreater(state.generation, old.generation)
        plugin = PersonalityPlugin()
        plugin.on_load(self.ctx)
        plugin.on_message(prepared, self.ctx)
        self.assertIn("已取消人格", self.backend.sent[-1][1])
        self.assertEqual(len(self.store.today_snapshot("测试成员", ROOM).messages), 1)
        self.assertEqual(self.store.personality(OTHER_ROOM), other)
        self.assertEqual(self.new_store().personality(ROOM), state)
        self.assertEqual(prepare_switch(self.message("/切换人格 取消"), self.store).data["personality_switch"], state)
        provider = Mock(return_value={"reply": "正常回答"})
        self.ctx._llm = Mock(complete_json=provider)
        self.ctx.llm_for(self.message("问题")).complete_json("原功能提示", "输入")
        sent_system = provider.call_args.args[0]
        self.assertTrue(sent_system.startswith("原功能提示"))
        self.assertNotIn("禁止聊政治", sent_system)

    def test_cancel_during_model_request_discards_old_personality_reply(self):
        state = self.store.set_personality(ROOM, "嘴臭")
        def cancel(system, user, **_kwargs):
            prepare_switch(self.message("/切换人格 取消"), self.store)
            return {"reply": "旧人格回答"}
        self.ctx._llm = Mock(complete_json=cancel)
        client = self.ctx.llm_for(self.message("问题"), personality=state)
        with self.assertRaises(PersonalityExpired):
            client.complete_json("功能", "输入")
        with self.assertRaises(PersonalityExpired):
            with self.store.personality_delivery_guard(state):
                self.fail("取消后不能发送旧人格回答")
        self.assertEqual(self.store.personality(ROOM).name, "默认")

    def test_runtime_switches_before_dispatch_and_ack_uses_same_state(self):
        app = object.__new__(BotApplication)
        app.config, app.members, app.plugins = {"chat_allowlist": []}, self.store, Mock()
        app._emit(self.message("/切换人格 嘴臭"))
        delivered = app.plugins.dispatch.call_args.args[0]
        self.assertEqual(self.store.personality(ROOM).name, "嘴臭")
        self.assertEqual(delivered.data["personality_switch"].name, "嘴臭")
        plugin = PersonalityPlugin()
        plugin.on_load(self.ctx)
        plugin.on_message(delivered, self.ctx)
        self.assertIn("已切换：嘴臭", self.backend.sent[-1][1])

    def test_admin_command_toggles_mention_chat_for_one_room(self):
        app = object.__new__(BotApplication)
        sent = []
        app.config, app.members = {"chat_allowlist": []}, self.store
        app.plugins = Mock()
        app.plugins.is_active.return_value = True
        app.service = Mock()
        app.service.send_text.side_effect = lambda room, text, **_kwargs: sent.append((room, text))
        self.store.room_settings[ROOM] = {"admins": [CAT], "aliases": [], "personality": "默认",
                                          "disabled_plugins": [], "context_hours": 6, "context_limit": 300,
                                          "plugin_options": {}}

        def run(text, sender=CAT):
            with patch("wxbot_framework.runtime.threading.Thread") as thread:
                thread.side_effect = lambda *args, **kwargs: Mock(start=lambda: kwargs["target"]())
                app._emit(self.message(text, sender=sender))

        run("/关闭对话", sender=OTHER)
        self.assertEqual(sent[-1][1], "只有管理员可以使用这个指令。")
        self.assertNotIn("mention_chat", self.store.disabled_plugins(ROOM))
        run("/关闭对话")
        self.assertEqual(sent[-1][1], "已关闭本群的对话功能。")
        self.assertIn("mention_chat", self.store.disabled_plugins(ROOM))
        self.assertNotIn("mention_chat", self.store.disabled_plugins(OTHER_ROOM))
        run("/关闭对话")
        self.assertEqual(sent[-1][1], "本群的对话功能已经关着。")
        run("/开启对话")
        self.assertEqual(sent[-1][1], "已开启本群的对话功能。")
        self.assertNotIn("mention_chat", self.store.disabled_plugins(ROOM))
        app.plugins.is_active.return_value = False
        run("/开启对话")
        self.assertEqual(sent[-1][1], "艾特对话在插件管理里是停用的，请先在后台打开。")
        self.assertNotIn("mention_chat", self.store.disabled_plugins(ROOM))
        app.plugins.is_active.return_value = True
        app._group_roles = {ROOM: ("test", time.monotonic(), {OTHER: "owner"})}
        run("/关闭对话", sender=OTHER)
        self.assertEqual(sent[-1][1], "已关闭本群的对话功能。")
        self.assertIn("mention_chat", self.store.disabled_plugins(ROOM))
        app._group_roles = {}
        app.service.group_member_role.return_value = "owner"
        run("/开启对话", sender=OTHER)
        self.assertEqual(sent[-1][1], "已开启本群的对话功能。")
        app.service.group_member_role.return_value = "admin"
        run("/关闭对话", sender=OTHER)
        self.assertEqual(sent[-1][1], "只有管理员可以使用这个指令。")
        self.assertNotIn("mention_chat", self.store.disabled_plugins(ROOM))

    def test_speak_activity_command_sets_one_room_threshold(self):
        app = object.__new__(BotApplication)
        sent = []
        app.config, app.members = {"chat_allowlist": []}, self.store
        app.plugins = Mock()
        app.plugins.is_active.return_value = True
        app.service = Mock()
        app.service.send_text.side_effect = lambda room, text, **_kwargs: sent.append((room, text))
        self.store.room_settings[ROOM] = {"admins": [CAT], "aliases": ["小助手"], "personality": "默认"}

        def run(text, sender=CAT):
            with patch("wxbot_framework.runtime.threading.Thread") as thread:
                thread.side_effect = lambda *args, **kwargs: Mock(start=lambda: kwargs["target"]())
                app._emit(self.message(text, sender=sender))

        run("/对话活跃度 2")
        self.assertEqual(sent[-1][1], "活跃值范围为0~1")
        self.assertEqual(self.store.room_speak_threshold(ROOM), 0.5)
        run("/对话活跃度")
        self.assertEqual(sent[-1][1], "活跃值范围为0~1")
        run("/对话活跃度 0.8", sender=OTHER)
        self.assertEqual(sent[-1][1], "只有管理员可以使用这个指令。")
        self.assertEqual(self.store.room_speak_threshold(ROOM), 0.5)
        run("/对话活跃度 0.8")
        self.assertEqual(sent[-1][1], "本群对话活跃度已设为 0.8。")
        self.assertEqual(self.store.room_speak_threshold(ROOM), 0.8)
        self.assertEqual(self.store.room_aliases(ROOM), ("小助手",))
        self.assertEqual(self.new_store().room_speak_threshold(ROOM), 0.8)
        self.assertEqual(self.store.room_speak_threshold(OTHER_ROOM), 0.5)
        run("/对话活跃度 0")
        self.assertEqual(self.store.room_speak_threshold(ROOM), 0)
        run("/对话活跃度 1")
        self.assertEqual(sent[-1][1], "本群对话活跃度已设为 1。")
        self.assertTrue(own_group_command("/对话活跃度 0.8"))

    def test_missing_or_unknown_switch_returns_usage_without_changing_persona(self):
        plugin = PersonalityPlugin()
        plugin.on_load(self.ctx)
        for command in ("/切换人格", "/切换人格 未知", "/切换人格 嘴臭 卑微"):
            prepared = prepare_switch(self.message(command), self.store)
            plugin.on_message(prepared, self.ctx)
            self.assertIn("用法", self.backend.sent[-1][1])
        self.assertEqual(self.store.personality(ROOM).name, "默认")

    def test_disabled_personality_plugin_does_not_apply_switch(self):
        app = object.__new__(BotApplication)
        app.config, app.members, app.plugins = {"chat_allowlist": []}, self.store, Mock()
        app.plugins.is_active.return_value = False
        app._emit(self.message("/切换人格 嘴臭"))
        self.assertEqual(self.store.personality(ROOM).name, "默认")
        prepare_switch(self.message("/切换人格 嘴臭", data={"bot_generated": True}), self.store)
        self.assertEqual(self.store.personality(ROOM).name, "默认")

    def test_owner_phone_can_switch_and_default_style_does_not_modify_system(self):
        router = TextRouter(include_self_groups=True)
        router.set_account(ROBOT)
        data = router.convert(ROOM, ROBOT, ROBOT + ":\n/切换人格 夸夸")
        self.assertTrue(data["dispatch_to_plugins"])
        provider = Mock(return_value={"reply": "回答"})
        self.ctx._llm = Mock(complete_json=provider)
        self.ctx.llm_for(self.message("问题")).complete_json("原功能提示", "输入")
        sent_system = provider.call_args.args[0]
        self.assertTrue(sent_system.startswith("原功能提示"))
        self.assertNotIn("禁止聊政治", sent_system)

    def test_summary_does_not_use_character_layers(self):
        self.store.record(self.message("今天要认真工作"))
        self.store.set_personality(ROOM, "嘴臭")
        provider = Mock(return_value={"summary": "总结内容"})
        self.ctx._llm = Mock(complete_json=provider)
        for command in ("/总结 测试成员", "/总结群聊"):
            self.plugin.on_message(self.message(command), self.ctx)
            system = provider.call_args.args[0]
            self.assertTrue(system.startswith("你负责总结"))
            self.assertNotIn("说话短", system)

    def test_personality_change_during_model_request_discards_summary(self):
        self.store.record(self.message("当天记录"))
        self.store.set_personality(ROOM, "嘴臭")
        def change(system, user, **_kwargs):
            self.store.set_personality(ROOM, "卑微")
            return {"summary": "旧人格结果"}
        self.ctx._llm = Mock(complete_json=change)
        self.plugin.on_message(self.message("/总结群聊"), self.ctx)
        self.assertEqual(self.backend.sent, [])

    def test_old_llm_session_does_not_call_provider_after_switch(self):
        state = self.store.set_personality(ROOM, "嘴臭")
        provider = Mock(return_value={"reply": "旧结果"})
        self.ctx._llm = Mock(complete_json=provider)
        client = self.ctx.llm_for(self.message("问题"), personality=state)
        self.store.set_personality(ROOM, "卑微")
        with self.assertRaises(PersonalityExpired):
            client.complete_json("功能", "输入")
        provider.assert_not_called()

    def test_context_keeps_recent_room_lines_and_drops_later_messages(self):
        for index in range(12):
            self.store.record(self.message(f"前文{index}", sequence=index + 1))
        self.store.record(self.message("其他人的话", sender=OTHER))
        self.store.record(self.message("其他群的话", room=OTHER_ROOM))
        self.store.record(self.message("/切换人格 嘴臭"))
        self.store.record(self.message("机器人输出", data={"bot_generated": True}))
        msg = self.chat("当前提问")
        self.store.record(self.message("当前提问之后才收到的消息", sequence=101))
        snapshot = self.store.conversation_snapshot(msg)
        self.assertEqual([row["text"] for row in snapshot.messages],
                         [f"前文{i}" for i in range(12)] + ["其他人的话", "机器人输出"])
        self.assertEqual(snapshot.messages[-1]["speaker"], "机器人")
        self.assertEqual(snapshot.current, msg.text)
        self.store.room_settings[ROOM] = {"context_hours": 6, "context_limit": 2}
        limited = self.store.conversation_snapshot(msg)
        self.assertEqual([row["text"] for row in limited.messages], ["机器人输出"])
        self.store.daily_clear = False
        self.store.room_settings[ROOM] = {"context_hours": 1, "context_limit": 300}
        self.now += timedelta(hours=7)
        later = self.chat("七小时后", sequence=200)
        aged = self.store.conversation_snapshot(later)
        self.assertEqual([row["text"] for row in aged.messages], [])

    def test_reply_sends_two_examples_and_keeps_the_rest_in_the_library(self):
        samples = "\n".join(f"<START>\n对方：例子{index}\n小机：回答{index}" for index in range(4))
        prompt = "人设。\n\n【对话示例】\n" + samples
        self.store.apply_personalities([{"name": "嘴臭", "prompt": prompt, "previous": "嘴臭"}])
        self.store.set_personality(ROOM, "嘴臭")
        self.assertIn("回答3", self.store.prompts()["嘴臭"])
        provider = Mock(return_value="回答")
        self.ctx._llm = Mock(chat=provider)
        self.ctx.llm_for(self.message("问题")).chat("只回眼前这个人", "输入")
        sent = provider.call_args.args[0]
        self.assertIn("回答0", sent)
        self.assertIn("回答1", sent)
        self.assertNotIn("回答3", sent)
        self.assertIn("人设", sent)

    def test_true_mention_dialogue_uses_persona_context_and_returns_real_at(self):
        self.store.set_personality(ROOM, "嘴臭")
        for index in range(3):
            self.store.record(self.message(f"我今天第{index}次摸鱼", sequence=index + 1))
        self.store.global_prompt = "只回眼前这个人"
        provider = Mock(return_value="你这效率，进度条看了都想请假。")
        plugin = self.setup_chat(provider)
        msg = self.chat("我今天又摸鱼了")
        plugin.on_message(msg, self.ctx)
        system, user = dialogue_args(provider)
        self.assertTrue(system.startswith("说话短"))
        self.assertNotIn("嘴臭", system)
        self.assertIn("只回眼前这个人", system)
        self.assertIn(GROUP_RULES, system)
        self.assertNotIn("不要写括号", system)
        self.assertNotIn("请用短句", system)
        self.assertEqual([item["role"] for item in user], ["user"])
        chat, _, task = user[0]["content"].partition("\n\n【现在是")
        self.assertEqual([line.split("：", 1)[1] for line in chat.splitlines()],
                         ["我今天第0次摸鱼", "我今天第1次摸鱼", "我今天第2次摸鱼", "@你 我今天又摸鱼了"])
        self.assertIn("轮到你说", task)
        self.assertNotIn(CAT, json.dumps(user, ensure_ascii=False))
        self.assertEqual(self.backend.sent[-1][2], msg.data["native_message_id"])
        self.assertFalse(self.backend.sent[-1][1].startswith("@"))

    def test_short_mouth_dialogue_is_plain_and_keeps_real_at_and_context(self):
        self.store.set_personality(ROOM, "嘴臭")
        self.store.record(self.message("今天写了三行代码", sequence=1))
        provider = Mock(return_value="```text\n**三行代码就敢吹，先把手上的任务搞定再说。**\n```")
        plugin = self.setup_chat(provider)
        plugin.on_message(self.chat("我已经很强了"), self.ctx)
        sent = self.backend.sent[-1]
        body = sent[1]
        self.assertEqual(sent[2], 100)
        self.assertEqual(body, "三行代码就敢吹，先把手上的任务搞定再说。")
        system, turns = dialogue_args(provider)
        self.assertIn("今天写了三行代码", turns[0]["content"])
        self.assertIn(GROUP_RULES, system)

    def test_summary_keeps_its_title_when_a_character_is_selected(self):
        self.store.record(self.message("今天写了三行代码，剩下的明天做"))
        self.store.set_personality(ROOM, "嘴臭")
        self.ctx._llm = Mock(complete_json=Mock(return_value={"summary": "代码写了三行，剩下的明天做。"}))
        self.plugin.on_message(self.message("/总结 测试成员"), self.ctx)
        self.assertTrue(self.backend.sent[-1][1].startswith("测试成员 今日聊天"))
        self.plugin.on_message(self.message("/总结群聊"), self.ctx)
        self.assertTrue(self.backend.sent[-1][1].startswith("今日群聊总结"))

    def test_short_mouth_idiom_reply_keeps_the_next_word_without_formatting(self):
        success = game_reply("嘴臭", True, "", "一心一意", "意气风发", "发愤图强")
        failure = game_reply("嘴臭", False, "末字和首字不相同", "一心一意", "乱写", "一心一意")
        self.assertIn("发愤图强", success)
        self.assertIn("接龙失败", failure)
        self.assertIn("一心一意", failure)

    def test_mention_of_other_person_and_bot_output_do_not_call_model(self):
        provider = Mock(return_value="回答")
        plugin = self.setup_chat(provider)
        for msg in (self.chat(at_members=(OTHER,)), self.chat(sequence=101, bot_generated=True),
                    self.message("@机器人 只是可见文字"), Message("私聊", CAT)):
            plugin.on_message(msg, self.ctx)
        provider.assert_not_called()
        self.assertEqual(self.backend.sent, [])

    def test_unbound_person_can_chat_and_bot_does_not_reply_to_id_text(self):
        plugin = self.setup_chat()
        plugin.on_message(self.chat(sender="wxid_unbound"), self.ctx)
        self.assertEqual(self.backend.sent[-1][1], "这是回答。")
        self.assertEqual(self.backend.sent[-1][2], 100)

    def test_cleared_current_message_or_day_change_does_not_reuse_history(self):
        plugin = self.setup_chat()
        msg = self.chat()
        self.store.clear(ROOM)
        plugin.on_message(msg, self.ctx)
        self.assertEqual(self.backend.sent, [])
        msg = self.chat(sequence=102)
        self.now += timedelta(seconds=1)
        plugin.on_message(msg, self.ctx)
        self.assertEqual(self.backend.sent, [(ROOM, "这是回答。", 102)])

    def test_clear_and_personality_change_during_chat_request_cancel_reply(self):
        for mutation in (lambda: self.store.clear(ROOM), lambda: self.store.set_personality(ROOM, "卑微")):
            self.store.set_personality(ROOM, "嘴臭")
            def change(*_args, **_kwargs):
                mutation()
                return "失效的结果"
            plugin = self.setup_chat(change)
            plugin.on_message(self.chat(), self.ctx)
        self.assertEqual(self.backend.sent, [])

    def test_personality_change_during_at_send_pacing_cancels_native_send(self):
        self.setup_chat()
        msg = self.chat()
        snapshot = self.store.conversation_snapshot(msg)
        state = self.store.set_personality(ROOM, "嘴臭")
        cancel = Mock(is_set=lambda: False)
        def wait(seconds):
            self.store.set_personality(ROOM, "卑微")
            return False
        cancel.wait = wait
        self.service._cancel = cancel
        with self.assertRaises(PersonalityExpired):
            self.ctx.reply_at(msg, "旧回复", display_name="测试成员",
                              delivery_guard=lambda: self.ctx.response_guard(snapshot, state))
        self.assertEqual(self.backend.sent, [])

    def test_long_reply_respects_byte_limit_including_mention_nickname(self):
        self.store.register("🌸" * 64, ROOM, CAT)
        plugin = self.setup_chat(Mock(return_value="中文🌸" * 190))
        plugin.on_message(self.chat(), self.ctx)
        self.assertGreater(len(self.backend.sent), 1)
        self.assertTrue(all(len(row[1].encode("utf-8")) <= 1023 for row in self.backend.sent))
        self.assertEqual(self.backend.sent[0][2], 100)
        self.assertTrue(all(len(row) == 2 for row in self.backend.sent[1:]))

    def test_invalid_model_reply_is_reported_without_deleting_context(self):
        self.store.record(self.message("历史", sequence=1))
        plugin = self.setup_chat(Mock(return_value=""))
        plugin.on_message(self.chat(), self.ctx)
        self.assertIn(self.backend.sent[-1][1], FAILED_LINES)
        self.assertEqual(len(self.store.conversation_snapshot(self.chat(sequence=101)).messages), 2)

    def test_reply_over_configured_limit_is_truncated(self):
        plugin = self.setup_chat(Mock(return_value="字" * 601))
        plugin.on_message(self.chat(), self.ctx)
        body = "".join(item[1] for item in self.backend.sent)
        self.assertEqual(body, "字" * 600)

    def test_idiom_game_skips_at_dialogue_and_style_keeps_correct_next_word(self):
        plugin = IdiomPlugin()
        plugin.on_load(self.ctx)
        plugin.games[ROOM] = Mock()
        plugin.on_message(self.chat(), self.ctx)
        self.assertEqual(self.backend.sent, [])
        for name in ("嘴臭", "卑微", "夸夸"):
            reply = game_reply(name, True, "正确", "一心一意", "意气风发", "发扬光大")
            self.assertIn("发扬光大", reply)
            self.assertIn("以“大”", reply)


class NativeAtReceiveTests(unittest.TestCase):
    def test_cdata_and_multiple_members_are_parsed_without_guessing_names(self):
        self.assertEqual(parse_at_members("<msgsource><atuserlist><![CDATA[wxid_a,amy123,wxid_a]]></atuserlist></msgsource>"),
                         ("wxid_a", "amy123"))
        self.assertEqual(parse_at_members("<msgsource><atuserlist>filehelper,坏名字,wxid_b</atuserlist></msgsource>"), ("wxid_b",))
        for source in ("", "@机器人", "<msgsource>", "<!DOCTYPE a [<!ENTITY x 'abc'>]><a>&x;</a>", "x" * 4096):
            self.assertEqual(parse_at_members(source), ())

    def test_visible_labels_are_removed_on_unicode_at_boundary(self):
        self.assertEqual(strip_at_labels("@机器 人\u2005@小明\u2005请看看这句话"), "请看看这句话")
        self.assertEqual(strip_at_labels("普通 @example.com 文本"), "普通 @example.com 文本")

    def test_native_metadata_marks_only_actual_robot_group_at(self):
        native = daily.ROOT / "native"
        if str(native) not in sys.path:
            sys.path.insert(0, str(native))
        from text_service import NativeTextService
        from filehelper_service import ReceivedTextMessage
        service = NativeTextService(pid=123)
        service.router.set_account(ROBOT)
        msg = ReceivedTextMessage(type=1, sender=ROOM.encode(), receiver=ROBOT.encode(),
                                  text=(CAT + ":\n@机器人\u2005你好").encode(),
                                  mention_source=f"<msgsource><atuserlist>{ROBOT}</atuserlist></msgsource>".encode())
        self.assertTrue(service._map_message(msg)["is_at_self"])
        msg.mention_source = f"<msgsource><atuserlist>{OTHER}</atuserlist></msgsource>".encode()
        self.assertFalse(service._map_message(msg)["is_at_self"])
        msg.mention_source = b""
        self.assertFalse(service._map_message(msg)["is_at_self"])
        msg.sender, msg.text = CAT.encode(), "普通私聊".encode()
        msg.mention_source = f"<msgsource><atuserlist>{ROBOT}</atuserlist></msgsource>".encode()
        self.assertFalse(service._map_message(msg)["is_at_self"])


if __name__ == "__main__":
    unittest.main()
