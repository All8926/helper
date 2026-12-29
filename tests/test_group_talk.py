"""群聊里真实出现过的问题：一次点名回两次、把别人的话安错人、插话不看场合。"""
import threading
import unittest
from datetime import timedelta

import test_chat_summary as daily
import test_proactive as proactive
from wxbot_framework.dialogue import nudges
from wxbot_framework.group_talk import bubbles, echoed, scored_reply, split_manner, spoken
from wxbot_framework.sdk import Message

ROOM, CAT, ROBOT, OTHER = daily.ROOM, daily.CAT, daily.ROBOT, daily.OTHER


class ThreadTests(unittest.TestCase):
    setUp = daily.DailySummaryTests.setUp
    new_store = daily.DailySummaryTests.new_store
    message = daily.DailySummaryTests.message
    model = daily.DailySummaryTests.model
    tearDown = proactive.PluginTests.tearDown
    start = proactive.PluginTests.start
    say = proactive.PluginTests.say
    at = proactive.PluginTests.at
    later = proactive.PluginTests.later

    def seen(self):
        return self.named[-1][1][-1]["content"]

    def test_glance_does_not_answer_a_mention_again(self):
        self.start(glance_minutes=2)
        self.plugin._watch_once(now=1000)
        self.at("今晚吃什么", 1)
        self.now += timedelta(seconds=10)
        self.plugin._watch_once(now=1130)
        self.assertEqual(len(self.backend.sent), 1)

    def test_nothing_is_interjected_while_a_mention_is_being_answered(self):
        self.start(glance_minutes=2)
        self.plugin._watch_once(now=1000)
        entered, release = threading.Event(), threading.Event()
        answer = self.ctx._llm.chat.side_effect

        def slow(system, user, tools=(), **options):
            if "没人点名叫你" not in user[-1]["content"]:
                entered.set()
                release.wait(5)
            return answer(system, user, tools, **options)

        self.ctx._llm.chat.side_effect = slow
        worker = threading.Thread(target=self.at, args=("今晚吃什么", 1))
        worker.start()
        self.assertTrue(entered.wait(5))
        self.now += timedelta(seconds=10)
        self.plugin._watch_once(now=1130)
        release.set()
        worker.join()
        self.assertEqual(len(self.backend.sent), 1)

    def test_the_same_wechat_message_delivered_twice_is_answered_once(self):
        self.start(unnamed=False)
        self.at("在吗", 1)
        again = self.message("@机器人\u2005在吗", sender=CAT, sequence=2,
                             data={"native_message_id": 1, "at_members": (ROBOT,), "is_at_self": True})
        self.store.record(again)
        self.plugin.on_message(again, self.ctx)
        self.assertEqual(len(self.backend.sent), 1)

    def test_a_queued_mention_sees_the_answer_before_it(self):
        self.start(unnamed=False)
        data = {"at_members": (ROBOT,), "is_at_self": True}
        first = self.message("@机器人\u2005明天下雨吗", sender=CAT, sequence=1, data={"native_message_id": 1, **data})
        second = self.message("@机器人\u2005推荐部电影", sender=OTHER, sequence=2, data={"native_message_id": 2, **data})
        for item in (first, second):
            self.store.record(item)
        for item in (first, second):
            self.plugin.on_message(item, self.ctx)
        self.assertEqual(len(self.backend.sent), 2)
        self.assertIn("你 → ", self.seen())
        self.assertIn("这是回答。", self.seen())

    def test_an_echo_is_asked_again_and_never_sent(self):
        self.start(unnamed=False)
        replies = iter(("测试成员：你就会复读吧", "复读也挑人"))
        self.ctx._llm.chat.side_effect = lambda *_args, **_options: next(replies)
        self.at("你就会复读吧", 1)
        self.assertEqual([item[1] for item in self.backend.sent], ["复读也挑人"])

    def test_history_keeps_who_was_mentioned_and_quoted(self):
        self.start(unnamed=False)
        self.say("@别人\u2005你是不是傻", 1, at_members=(OTHER,), is_at_self=False)
        quoted = Message("这也太贵了", ROOM, sender_id=OTHER, is_group=True, session_id="test", sequence=2, type=49,
                         data={"app_type": 57, "quoted_message": {"author": "测试成员", "kind": "text", "text": "新显卡一万二",
                                                                  "available": True, "truncated": False}})
        self.store.record(quoted)
        self.at("你觉得呢", 3)
        self.assertIn("@别人", self.seen())
        self.assertIn("新显卡一万二", self.seen())

    def test_two_unknown_members_have_different_names(self):
        self.start(unnamed=False)
        self.say("我支持红队", 1, sender="wxid_unknown_a")
        self.say("我支持蓝队", 2, sender="wxid_unknown_b")
        self.at("谁赢了", 3)
        names = {line.split("：")[0] for line in self.seen().splitlines() if "我支持" in line}
        self.assertEqual(len(names), 2)

    def test_four_character_lines_stay_in_the_chat(self):
        self.start()
        self.say("今天好累", 1)
        self.assertIn("今天好累", [row["text"] for row in self.store.recent_room_lines(ROOM, 600, 10)])

    def test_a_low_score_stays_quiet(self):
        self.start()
        for sequence, reply in enumerate(("0", "1\n要不吃烧烤", "3"), start=1):
            with self.subTest(reply=reply):
                self.unnamed = reply
                self.say(f"我跟老王说点事{sequence}", sequence)
                self.plugin._watch_once(now=self.later(60 * sequence))
                self.assertEqual(self.backend.sent, [])
        self.assertEqual(len(self.spoken), 3)

    def test_a_line_to_someone_else_never_reaches_the_model(self):
        self.start()
        self.say("@别人\u2005你周末去不去", 1, at_members=(OTHER,), is_at_self=False)
        self.plugin._watch_once(now=self.later())
        self.assertEqual(self.spoken, [])

    def test_personality_name_is_a_label_and_not_a_way_to_call_the_bot(self):
        self.start(unnamed=False, aliases=["小机"])
        self.store.personalities = [{"name": "通用", "prompt": "看人说话。", "enabled": True}]
        self.store.set_personality(ROOM, "通用", mirror=False)
        self.at("在吗", 1)
        system, turns = self.named[-1]
        self.assertTrue(system.startswith("看人说话。"))
        self.assertNotIn("通用", system + turns[-1]["content"])
        self.assertIn("小机", turns[-1]["content"])
        self.assertFalse(self.plugin._talking_to_bot(ROOM, [{"sender_id": CAT, "text": "通用汽车涨了", "age_seconds": 9}]))

    def test_care_rules_hold_without_any_personality(self):
        self.start(unnamed=False)
        self.at("在吗", 1)
        self.assertIn("12356", self.named[-1][0])

    def test_filler_never_reaches_the_model(self):
        self.start()
        for sequence, text in enumerate(("哈哈哈", "收到", "[捂脸]"), start=1):
            self.say(text, sequence)
            self.plugin._watch_once(now=self.later(60 * sequence))
        self.assertEqual(self.spoken, [])


class WordingTests(unittest.TestCase):
    def test_how_someone_talks_to_the_bot_moves_next_to_their_line(self):
        head, tail = "和最新说法冲突时，以最新说法为准。\n核心印象：\n", "- 大飞：档案：养了只猫"
        rest, manner = split_manner(f"{head}- 大飞：档案：跟机器人爱互损。\n- 老周：档案：跟机器人只问正事\n{tail}", "大飞")
        self.assertEqual(manner, "跟机器人爱互损")
        self.assertEqual(rest, f"{head}- 老周：档案：跟机器人只问正事\n{tail}")
        self.assertEqual(split_manner("", "大飞"), ("", ""))
        self.assertNotIn("核心印象", split_manner(f"{head}- 大飞：档案：跟机器人爱互损", "大飞")[0])

    def test_reminders_only_come_with_the_matching_question(self):
        for text, word in (("你几点起的", "没有身体"), ("发你帮我转一下行不", "别答应"), ("北京明天冷不冷啊", "别报数字"),
                           ("你上次不是答应请我喝奶茶吗", "别认"), ("大飞说谁疯了", "先给答案")):
            with self.subTest(text=text):
                self.assertIn(word, nudges(text))
        for text in ("我把咖啡洒键盘上了", "你觉得晚上吃啥好", "你说周末去哪玩", "升职啦", "Excel怎么合并两列"):
            with self.subTest(text=text):
                self.assertEqual(nudges(text), "")

    def test_score_is_split_from_the_line(self):
        for text, expected in (("2\n堵车呗", (2, "堵车呗")), ("0", (0, "")), ("3", (0, "")), ("堵车呗", (3, "堵车呗")),
                               ("3个人够了", (3, "3个人够了")), ("", (3, ""))):
            with self.subTest(text=text):
                self.assertEqual(scored_reply(text), expected)

    def test_copied_transcript_labels_are_removed(self):
        self.assertEqual(spoken("[14:33] 小机：在呢", ("小机",)), "在呢")
        self.assertEqual(spoken("你 → 晚晚：在呢"), "在呢")
        self.assertEqual(spoken("你：在\n你：说"), "在\n说")
        self.assertEqual(spoken("时间：八点"), "时间：八点")
        self.assertEqual(spoken("（引用阿杰「新剪的头发（短）」）挺精神"), "挺精神")
        self.assertEqual(spoken("看着不错\n[图片]"), "看着不错")
        self.assertEqual(spoken("[图片]"), "")
        self.assertEqual(spoken("@你 @晚晚 在呢", ("晚晚",)), "在呢")
        self.assertEqual(spoken("# 什么意外啊"), "什么意外啊")
        self.assertEqual(spoken("（按规则收起玩笑。）\n先稳住"), "先稳住")
        self.assertEqual(spoken("[捂脸]"), "[捂脸]")

    def test_repeating_someone_word_for_word_is_an_echo(self):
        rows = [{"text": "@机器人\u2005破机器人就会复读，菜得抠脚", "speaker": "大飞"}, {"text": "哈哈", "speaker": "晚晚"}]
        self.assertTrue(echoed("破机器人就会复读，菜得抠脚", rows))
        self.assertFalse(echoed("我复读也挑人", rows))
        self.assertFalse(echoed("哈哈", rows))

    def test_only_short_lines_become_separate_messages(self):
        self.assertEqual(bubbles("在\n说"), ["在", "说"])
        for whole in ("在", "1. 重启\n2. 换线", "一\n二\n三\n四", "短\n" + "长" * 80):
            with self.subTest(whole=whole):
                self.assertEqual(bubbles(whole), [whole])


if __name__ == "__main__":
    unittest.main()
