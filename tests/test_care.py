"""轻生、诈骗和病丧不带人格，电话由程序保证。"""
import unittest
from unittest.mock import Mock

import test_chat_summary as daily
import test_proactive as proactive
from wxbot_framework.care import CRISIS, ILL, SCAM, asleep_line, care_kind, careful, said_before, word_kind
from wxbot_framework.llm import LLMError

ROOM, CAT = daily.ROOM, daily.CAT


class KindTests(unittest.TestCase):
    def test_the_model_decides_and_words_only_fill_in(self):
        self.assertEqual(care_kind(Mock(one_word=Mock(return_value="危")), "药我攒了一整瓶了"), CRISIS)
        self.assertEqual(care_kind(Mock(one_word=Mock(return_value="无")), "这游戏打得我想跳楼"), "")
        self.assertEqual(care_kind(Mock(one_word=Mock(return_value="气")), "又输了不想活了"), "")
        self.assertEqual(care_kind(Mock(one_word=Mock(side_effect=LLMError("超时"))), "我不想活了"), CRISIS)
        self.assertEqual(care_kind(Mock(one_word=Mock(return_value="不清楚")), "晚上吃啥"), "")

    def test_the_model_sees_what_the_same_person_said_before(self):
        ask = Mock(return_value="危")
        rows = [{"sender_id": "a", "text": "不想活了"}, {"sender_id": "b", "text": "吃啥"}, {"sender_id": "bot", "text": "身边有人吗"}]
        care_kind(Mock(one_word=ask), "没人，就我自己", said_before(rows, "a", "bot"))
        self.assertEqual(ask.call_args.args[1], "他前面说：不想活了\n机器人问他：身边有人吗\n最后这句：没人，就我自己")
        self.assertEqual(said_before(rows, "c", "bot"), [])

    def test_words_catch_the_plain_cases(self):
        for text, kind in (("我真的不想活了", CRISIS), ("好想死", CRISIS), ("活着真没意思", CRISIS), ("我想跳楼", CRISIS),
                           ("他让我报验证码", SCAM), ("我爸昨晚进ICU了", ILL), ("笑死我了", ""), ("想死你了", ""),
                           ("周末不想活动", ""), ("跳楼价清仓", ""), ("钱转你了查收下", ""), ("困得想死", "")):
            with self.subTest(text=text):
                self.assertEqual(word_kind(text), kind)
        self.assertEqual(word_kind("没人", ["他前面说：不想活了"]), CRISIS)

    def test_help_does_not_depend_on_the_model(self):
        self.assertIn("12356", careful(CRISIS, lambda _system: "你在哪"))
        self.assertEqual(careful(CRISIS, lambda _system: "打12356"), "打12356")
        broken = Mock(side_effect=LLMError("超时"))
        self.assertIn("12356", careful(CRISIS, broken))
        self.assertIn("110", careful(SCAM, broken))
        with self.assertRaises(LLMError):
            careful(ILL, broken)
        self.assertIn("12356", asleep_line("我不想活了", "睡了"))
        self.assertEqual(asleep_line("在吗", "睡了"), "睡了")


class CareReplyTests(unittest.TestCase):
    setUp = daily.DailySummaryTests.setUp
    new_store = daily.DailySummaryTests.new_store
    message = daily.DailySummaryTests.message
    model = daily.DailySummaryTests.model
    tearDown = proactive.PluginTests.tearDown
    start = proactive.PluginTests.start
    say = proactive.PluginTests.say
    at = proactive.PluginTests.at
    later = proactive.PluginTests.later

    def sent(self):
        return "".join(item[1] for item in self.backend.sent)

    def test_personality_is_dropped_for_a_crisis_and_back_afterwards(self):
        self.start(unnamed=False)
        self.store.personalities = [{"name": "毒舌", "prompt": "嘴最毒的损友。", "enabled": True}]
        self.store.set_personality(ROOM, "毒舌", mirror=False)
        self.at("我不想活了", 1)
        self.assertTrue(any("损友" not in system for system, _turns in self.named))
        self.assertIn("12356", self.sent())
        self.at("在吗", 2, sender=daily.OTHER)
        self.assertIn("损友", self.named[-1][0])

    def test_a_crisis_is_answered_when_the_chat_model_is_down(self):
        self.start(unnamed=False)
        self.ctx._llm.chat.side_effect = LLMError("超时")
        self.at("我不想活了", 1)
        self.assertIn("12356", self.sent())

    def test_a_crisis_is_answered_even_without_a_mention(self):
        self.start(speak=0.0)
        self.say("活着真没意思", 1)
        self.plugin._watch_once(now=self.later())
        self.assertIn("12356", self.sent())

    def test_illness_still_has_to_pass_the_speak_check(self):
        self.start(speak=0.0)
        self.say("我爸住院了", 1)
        self.plugin._watch_once(now=self.later())
        self.assertEqual(self.sent(), "")


if __name__ == "__main__":
    unittest.main()
