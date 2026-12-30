"""会话长期记忆：书签、摘要、检索和旧档案迁移。不连接微信或外部模型。"""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from wxbot_framework.llm import LLMError
from wxbot_framework.members import MemberStore
from wxbot_framework import memory as memory_module
from wxbot_framework.memory import (MemoryStore, MemoryWorker, VectorCache, _client, _payload, background_text,
                                    build_batches, embed_texts, match_query, merge_ranked, normalize_memory,
                                    normalize_summary_text, parse_keeper, parse_ops, pending_messages, recall_query,
                                    render_background)
from wxbot_framework.sdk import Message

ROOT = Path(__file__).resolve().parent.parent
ROOM = "123@chatroom"
ROBOT, AMY, BOB = "wxid_robot", "wxid_amy", "wxid_bob"


class MemoryFixture(unittest.TestCase):
    def setUp(self):
        scratch = ROOT / ".runtime/tests"
        scratch.mkdir(parents=True, exist_ok=True)
        self.temporary = tempfile.TemporaryDirectory(dir=scratch)
        self.root = Path(self.temporary.name)
        self.path = self.root / "members.json"
        self.path.write_text(json.dumps({
            "database_file": "data.sqlite3", "history_enabled": True,
            "groups": {ROOM: []},
        }, ensure_ascii=False), encoding="utf-8")
        self.now = datetime(2026, 10, 10, 8, tzinfo=timezone.utc)
        self.store = MemberStore(self.path, ROBOT, now=lambda: self.now)
        self.store.initialize()
        self.memory = MemoryStore(self.store)

    def tearDown(self):
        self.store.close()
        self.temporary.cleanup()

    def say(self, text, sender=AMY, sequence=1):
        self.store.record(Message(text, ROOM, sender_id=sender, is_group=True,
                                  session_id="test", sequence=sequence))
        self.now += timedelta(minutes=11)


class PureTests(unittest.TestCase):
    def test_summary_truncates_at_400_characters(self):
        self.assertEqual(len(normalize_summary_text({"summary": "啊" * 900})), 400)

    def test_reply_clips_a_stored_summary_at_the_cap(self):
        text = render_background("啊" * 900, [], [], {})
        self.assertIn("啊" * 400, text)
        self.assertNotIn("啊" * 401, text)

    def test_ops_without_summary_do_not_invent_one(self):
        text, ops = parse_keeper(
            json.dumps({"ops": []}), known={}, locked_dates=set(), source_ids=[], source_dates={})
        self.assertIsNone(text)
        self.assertEqual(ops, [])

    def test_keeper_payload_previews_a_long_diary(self):
        long = "详" * 900
        body = json.loads(_payload(
            [{"id": 1, "sender_id": "a", "speaker": "甲", "bot": False, "day": "2026-10-10", "text": "火锅"}],
            "旧摘要", [],
            [{"id": "x", "layer": "archive", "subject": "", "title": "2026-10-10 晚饭", "content": long}]))
        preview = body["related"][0]["content"]
        self.assertEqual(len(preview), 400)
        self.assertTrue(long.startswith(preview))
        self.assertEqual(body["core"], [])

        day = json.loads(_payload([
            {"id": 1, "sender_id": "a", "speaker": "甲", "bot": False, "day": "2026-10-10", "text": "火锅"},
            {"id": 2, "sender_id": "a", "speaker": "甲", "bot": True, "day": "2026-10-10", "text": "好"},
            {"id": 3, "sender_id": "b", "speaker": "乙", "bot": False, "day": "2026-10-10", "text": "我也去"},
        ], "", [], []))
        self.assertEqual(list(day), ["round_dates", "summary", "core", "related", "people", "messages"])
        self.assertEqual(day["round_dates"], ["2026-10-10"])
        self.assertEqual(day["people"], [
            {"sender_id": "a", "speaker": "甲"},
            {"sender_id": "b", "speaker": "乙"},
        ])
        self.assertEqual([list(person) for person in day["people"]], [["sender_id", "speaker"]] * 2)
        self.assertEqual(day["messages"], [
            {"id": 1, "person": 0, "bot": False, "text": "火锅"},
            {"id": 2, "person": 0, "bot": True, "text": "好"},
            {"id": 3, "person": 1, "bot": False, "text": "我也去"},
        ])
        self.assertEqual([list(message) for message in day["messages"]], [["id", "person", "bot", "text"]] * 3)

        renamed = json.loads(_payload([
            {"id": 1, "sender_id": "a", "speaker": "甲", "bot": False, "day": "2026-10-10", "text": "一"},
            {"id": 2, "sender_id": "a", "speaker": "甲二", "bot": False, "day": "2026-10-10", "text": "二"},
        ], "", [], []))
        self.assertEqual(renamed["people"], [
            {"sender_id": "a", "speaker": "甲"},
            {"sender_id": "a", "speaker": "甲二"},
        ])
        self.assertEqual([message["person"] for message in renamed["messages"]], [0, 1])
        self.assertTrue(all("date" not in message for message in renamed["messages"]))

        split = json.loads(_payload([
            {"id": 4, "sender_id": "a", "speaker": "甲", "bot": False, "day": "2026-10-11", "text": "明天"},
            {"id": 5, "sender_id": "a", "speaker": "甲", "bot": False, "day": "2026-10-10", "text": "今天"},
        ], "", [], []))
        self.assertEqual(split["round_dates"], ["2026-10-10", "2026-10-11"])
        self.assertEqual(split["people"], [{"sender_id": "a", "speaker": "甲"}])
        self.assertEqual(split["messages"], [
            {"id": 4, "person": 0, "bot": False, "date": "2026-10-11", "text": "明天"},
            {"id": 5, "person": 0, "bot": False, "date": "2026-10-10", "text": "今天"},
        ])
        self.assertEqual([list(message) for message in split["messages"]],
                         [["id", "person", "bot", "date", "text"]] * 2)

    def test_old_diary_cannot_be_changed_or_removed(self):
        known = {"old": {"id": "old", "layer": "archive", "title": "2026-01-01 旧事", "content": "爬山"}}
        raw = json.dumps({"ops": [{"op": "delete", "id": "old"},
                                  {"op": "update", "id": "old", "content": "改掉"}]})
        self.assertEqual(parse_ops(raw, known=known, locked_dates={"2026-10-10"},
                                   source_ids=[3], source_dates={3: "2026-10-10"}), [])

    def test_batches_keep_at_most_seven_days(self):
        messages = [{"day": f"2026-10-{day:02d}", "text": "一句"} for day in range(1, 9)]
        batches = build_batches(messages)
        self.assertEqual(len(batches), 2)
        self.assertEqual(len(batches[0]), 7)

    def test_configured_urls_are_posted_unchanged(self):
        options = normalize_memory({
            "base_url": "https://ark.cn-beijing.volces.com/api/v3/chat/completions",
            "api_key": "secret", "model": "doubao-seed", "timeout_seconds": 20, "max_tokens": 200,
            "embedding": {"base_url": "https://ark.cn-beijing.volces.com/api/v3/embeddings",
                          "api_key": "secret", "model": "doubao-embedding-text-240715", "timeout_seconds": 8},
        })
        self.assertEqual(_client(options).endpoint, options["base_url"])
        seen = {}

        def fake_post(url, payload, timeout, api_key, label="大模型"):
            seen["url"] = url
            return {"data": [{"index": 0, "embedding": [0.2, 0.4]}]}

        with patch("wxbot_framework.memory.post_json", fake_post):
            self.assertEqual(embed_texts(options, ["火锅"]), [[0.2, 0.4]])
        self.assertEqual(seen["url"], options["embedding"]["base_url"])

    def test_multimodal_vector_sends_typed_text_and_reads_one_embedding(self):
        seen = []

        def fake_post(url, payload, timeout, api_key, label="大模型"):
            seen.append(payload["input"])
            return {"data": {"embedding": [0.1, 0.2], "object": "embedding"}}

        options = normalize_memory({
            "embedding": {
                "base_url": "https://ark.cn-beijing.volces.com/api/v3/embeddings/multimodal",
                "api_key": "secret", "model": "doubao-embedding-vision-251215", "timeout_seconds": 8,
            },
        })
        with patch("wxbot_framework.memory.post_json", fake_post):
            self.assertEqual(embed_texts(options, ["火锅", "爬山"]), [[0.1, 0.2], [0.1, 0.2]])
        self.assertEqual(seen, [[{"type": "text", "text": "火锅"}], [{"type": "text", "text": "爬山"}]])

    def test_merge_prefers_items_found_by_both_sides(self):
        keyword = [{"id": "a"}, {"id": "b"}]
        vector = [{"id": "b"}, {"id": "c"}]
        self.assertEqual([item["id"] for item in merge_ranked(keyword, vector, 3)], ["b", "a", "c"])


class StoreTests(MemoryFixture):
    def test_duplicate_content_is_not_added_again(self):
        self.say("我很喜欢吃火锅", sequence=1)
        message = self.memory.load_messages(ROOM)[-1]
        op = {"op": "add", "layer": "core", "subject": AMY, "title": "喜好",
              "content": "这个人很喜欢吃火锅", "source_ids": [message["id"]]}
        self.assertTrue(self.memory.commit(ROOM, [op, dict(op)], "", message, 0, {}))
        cores = [item for item in self.memory.list_items(ROOM) if item["layer"] == "core"]
        self.assertEqual(len(cores), 1)

    def test_current_speaker_stays_resident_and_others_do_not(self):
        self.say("甲", sequence=1)
        message = self.memory.load_messages(ROOM)[-1]
        self.memory.commit(ROOM, [
            {"op": "add", "layer": "core", "subject": AMY, "title": "喜好", "content": "这个人很喜欢吃火锅", "source_ids": []},
            {"op": "add", "layer": "core", "subject": BOB, "title": "喜好", "content": "那个人喜欢打篮球", "source_ids": []},
        ], "早些时候约了吃饭", message, 0, {})
        amy = background_text(self.store, ROOM, [AMY], "今天吃什么")
        bob = background_text(self.store, ROOM, [BOB], "今天吃什么")
        self.assertIn("这个人很喜欢吃火锅", amy)
        self.assertNotIn("打篮球", amy)
        self.assertIn("打篮球", bob)
        self.assertIn("早些时候约了吃饭", amy)

    def test_keyword_still_works_when_embedding_fails(self):
        self.say("甲", sequence=1)
        message = self.memory.load_messages(ROOM)[-1]
        self.memory.commit(ROOM, [
            {"op": "add", "layer": "archive", "subject": "", "title": "2026-10-10 晚饭",
             "content": "大家晚上去吃火锅", "source_ids": []},
        ], "", message, 0, {})
        config = self.root / "memory.json"
        config.write_text(json.dumps({
            "base_url": "https://example.com/v1", "api_key": "secret", "model": "demo",
            "timeout_seconds": 20, "max_tokens": 200,
            "embedding": {"base_url": "https://example.com/v1", "api_key": "secret",
                          "model": "embed", "timeout_seconds": 8},
        }), encoding="utf-8")
        with patch("wxbot_framework.memory.embed_texts", side_effect=LLMError("嵌入超时")):
            text = background_text(self.store, ROOM, [BOB], "火锅", config)
        self.assertIn("大家晚上去吃火锅", text)

    def test_failed_summary_does_not_move_the_bookmark(self):
        for index in range(30):
            self.say(f"聊天记录第{index}条", sequence=index + 1)
        config = self.root / "memory.json"
        config.write_text(json.dumps({
            "base_url": "https://example.com/v1", "api_key": "secret", "model": "demo",
            "timeout_seconds": 20, "max_tokens": 200,
            "embedding": {"base_url": "", "api_key": "", "model": "", "timeout_seconds": 8},
        }), encoding="utf-8")
        worker = MemoryWorker(self.store, config, start=False)
        self.addCleanup(worker.stop)
        client = Mock()
        client.chat.side_effect = ValueError("整理失败")
        with patch("wxbot_framework.memory._client", return_value=client):
            worker.run_room(ROOM)
        self.assertIsNone(self.memory.progress(ROOM)["until_id"])
        self.assertEqual(client.chat.call_count, 1)

    def test_one_model_call_saves_summary_and_fact(self):
        for index in range(30):
            self.say(f"聊天记录第{index}条", sequence=index + 1)
        config = self.root / "memory.json"
        config.write_text(json.dumps({
            "base_url": "https://example.com/v1", "api_key": "secret", "model": "demo",
            "timeout_seconds": 20, "max_tokens": 200,
            "embedding": {"base_url": "", "api_key": "", "model": "", "timeout_seconds": 8},
        }), encoding="utf-8")
        worker = MemoryWorker(self.store, config, start=False)
        self.addCleanup(worker.stop)
        source = self.memory.load_messages(ROOM)[0]["id"]
        client = Mock()
        client.chat.return_value = json.dumps({
            "summary": "还在数第几条",
            "ops": [{"op": "add", "layer": "core", "subject": AMY, "title": "习惯",
                     "content": "对方在数第几条", "source_ids": [source]}],
        }, ensure_ascii=False)
        with patch("wxbot_framework.memory._client", return_value=client):
            worker.run_room(ROOM)
        self.assertEqual(client.chat.call_count, 1)
        self.assertFalse(client.complete_json.called)
        self.assertEqual(self.memory.progress(ROOM)["summary"], "还在数第几条")
        self.assertIn("对方在数第几条", [item["content"] for item in self.memory.list_items(ROOM)])

    def test_unconfigured_memory_model_does_not_call_the_chat_model(self):
        worker = MemoryWorker(self.store, self.root / "missing.json", start=False)
        self.addCleanup(worker.stop)
        with patch("wxbot_framework.memory._client") as client:
            worker.run_room(ROOM)
        client.assert_not_called()

    def test_generation_change_discards_the_batch(self):
        self.say("一句", sequence=1)
        message = self.memory.load_messages(ROOM)[-1]
        with self.store._connection() as db:
            db.execute("UPDATE chat_buffers SET generation=2 WHERE account=? AND room=?", (ROBOT, ROOM))
        saved = self.memory.commit(ROOM, [
            {"op": "add", "layer": "core", "subject": AMY, "title": "喜好", "content": "这个人很喜欢吃火锅", "source_ids": []},
        ], "", message, 0, {})
        self.assertFalse(saved)
        self.assertEqual(self.memory.list_items(ROOM), [])

    def test_old_facts_and_diaries_migrate_once(self):
        self.say("原文还在", sequence=1)
        with self.store._connection() as db:
            db.execute("INSERT INTO person_facts(account,room,sender_id,facts,updated_at) VALUES(?,?,?,?,?)",
                       (ROBOT, ROOM, AMY, json.dumps(["这个人很喜欢吃火锅"]), "2026-10-01T00:00:00+00:00"))
            db.execute("INSERT INTO room_digests(account,room,local_day,summary) VALUES(?,?,?,?)",
                       (ROBOT, ROOM, "2026-10-09", "大家约了爬山"))
        self.assertTrue(self.memory.migrate(ROOM))
        texts = [item["content"] for item in self.memory.list_items(ROOM)]
        self.assertIn("这个人很喜欢吃火锅", texts)
        self.assertIn("大家约了爬山", texts)
        self.assertIsNotNone(self.memory.progress(ROOM)["until_id"])
        self.assertFalse(self.memory.migrate(ROOM))

    def test_messages_outside_the_window_wait_for_a_gap(self):
        messages = []
        moment = datetime(2026, 10, 10, 8, tzinfo=timezone.utc)
        for index in range(30):
            messages.append({"id": index + 1, "window_text": "一", "memorable": True,
                             "at": moment, "day": "2026-10-10", "text": "一"})
            moment += timedelta(minutes=11)
        pending = pending_messages(messages, None)
        self.assertEqual([item["id"] for item in pending], list(range(1, 7)))

    def test_reading_after_the_bookmark_finds_the_same_next_batch(self):
        for index in range(40):
            self.say(f"聊天记录第{index}条", sequence=index + 1)
        everything = self.memory.load_messages(ROOM)
        for bookmark in (None, 3, 10, 16, 39, 40):
            with self.subTest(bookmark=bookmark):
                later = self.memory.load_messages(ROOM, bookmark)
                self.assertEqual([row["id"] for row in later],
                                 [row["id"] for row in everything if bookmark is None or row["id"] > bookmark])
                self.assertEqual([row["id"] for row in pending_messages(later, bookmark)],
                                 [row["id"] for row in pending_messages(everything, bookmark)])

    def test_prepare_only_reads_what_came_after_the_bookmark(self):
        for index in range(40):
            self.say(f"聊天记录第{index}条", sequence=index + 1)
        rows = self.memory.load_messages(ROOM)
        self.memory.commit(ROOM, [], "前十条聊过了", rows[9], 0, {})
        with patch.object(self.memory, "load_messages", wraps=self.memory.load_messages) as load:
            prepared = self.memory.prepare(ROOM)
        load.assert_called_once_with(ROOM, rows[9]["id"])
        self.assertEqual(prepared["batch"][0]["id"], rows[10]["id"])
        self.assertEqual(prepared["summary"], "前十条聊过了")


class RecallTests(MemoryFixture):
    """回复前找长期记忆：按当前这句找，向量解析一次后留在内存里。"""

    VECTORS = {"火锅": [1.0, 0.0, 0.0], "爬山": [0.0, 1.0, 0.0], "篮球": [0.6, 0.0, 0.8]}

    def remember(self, *titles, model="embed"):
        self.say("一句", sequence=1)
        message = self.memory.load_messages(ROOM)[-1]
        ops = [{"op": "add", "layer": "archive", "subject": "", "title": f"2026-10-10 {title}",
                "content": f"大家聊过{title}", "source_ids": []} for title in titles]
        vectors = {memory_module._norm(f"2026-10-10 {title}\n大家聊过{title}"): (self.VECTORS[title], model)
                   for title in titles}
        self.assertTrue(self.memory.commit(ROOM, ops, "", message, 0, vectors))
        return {item["title"].split()[-1]: item for item in self.memory.list_items(ROOM)}

    def found(self, vector, model="embed"):
        return [item["title"].split()[-1] for item in self.memory.search_vector(ROOM, vector, model, 8)]

    def test_the_current_line_leads_the_query_and_reaches_keyword_search(self):
        earlier = ["周末加班到半夜才回家", "老板又临时改需求真烦", "楼下新开的奶茶排长队", "昨晚球赛踢得太难看",
                   "地铁早高峰挤成照片", "谁借我充电宝救急", "快递驿站又弄丢包裹", "午饭外卖等了一小时",
                   "空调遥控器找不着了", "明早记得带伞出门", "游戏更新之后卡得很", "猫把花瓶打碎一地"]
        query = recall_query("上次说的火锅店叫什么", [*earlier, "甲「那家店不错」"])
        lines = query.split("\n")
        self.assertEqual(lines[0], "上次说的火锅店叫什么")
        self.assertEqual(lines[1], "甲「那家店不错」")
        self.assertLessEqual(len(query), 400)
        match = match_query(query)
        for token in ("火锅", "锅店"):
            self.assertIn(f'"{token}"', match)
        # 原来的拼法把当前这句放在最后，关键词检索取前 64 个词时排不进去。
        self.assertNotIn('"火锅"', match_query("\n".join([*earlier, "上次说的火锅店叫什么"])[-400:]))

    def test_query_skips_repeats_and_blank_lines(self):
        self.assertEqual(recall_query("吃什么", ["吃什么", "", "  ", "随便"]), "吃什么\n随便")
        self.assertEqual(recall_query("", ["前一句", "后一句"]), "后一句\n前一句")
        self.assertEqual(recall_query("", []), "")
        self.assertEqual(len(recall_query("长" * 900)), 400)

    def test_vector_search_ranks_by_similarity_and_skips_other_models(self):
        self.remember("火锅", "爬山", "篮球")
        self.assertEqual(self.found([1.0, 0.0, 0.0]), ["火锅", "篮球"])
        self.assertEqual(self.found([0.0, 1.0, 0.0]), ["爬山"])
        self.assertEqual(self.found([1.0, 0.0, 0.0], model="other"), [])
        self.assertEqual(self.found([1.0, 0.0]), [])
        self.assertEqual(self.found([0.0, 0.0, 0.0]), [])

    def test_vectors_are_parsed_once_and_reread_after_a_change(self):
        items = self.remember("火锅", "爬山")
        with patch("wxbot_framework.memory._parse_vector", wraps=memory_module._parse_vector) as parse:
            self.assertEqual(self.found([1.0, 0.0, 0.0]), ["火锅"])
            self.assertEqual(parse.call_count, 2)
            self.assertEqual(self.found([0.0, 1.0, 0.0]), ["爬山"])
            self.assertEqual(MemoryStore(self.store).search_vector(ROOM, [0.0, 1.0, 0.0], "embed", 8)[0]["id"],
                             items["爬山"]["id"])
            self.assertEqual(parse.call_count, 2)
            # 爬山这条换了向量，只重新读这一条。
            self.now += timedelta(minutes=1)
            message = self.memory.load_messages(ROOM)[-1]
            self.memory.commit(ROOM, [{"op": "update", "id": items["爬山"]["id"], "title": "", "content": "改成去吃火锅",
                                       "subject": None}], "", message, 0,
                               {memory_module._norm("2026-10-10 爬山\n改成去吃火锅"): ([0.9, 0.1, 0.0], "embed")})
            self.assertEqual(self.found([1.0, 0.0, 0.0]), ["火锅", "爬山"])
            self.assertEqual(parse.call_count, 3)
            # 删掉的条目不再出现。
            self.memory.commit(ROOM, [{"op": "delete", "id": items["火锅"]["id"]}], "", message, 0, {})
            self.assertEqual(self.found([1.0, 0.0, 0.0]), ["爬山"])
            self.assertEqual(parse.call_count, 3)

    def test_update_without_a_new_vector_keeps_the_old_one(self):
        items = self.remember("火锅")
        self.now += timedelta(minutes=1)
        message = self.memory.load_messages(ROOM)[-1]
        self.memory.commit(ROOM, [{"op": "update", "id": items["火锅"]["id"], "title": "", "content": "大家聊过重庆火锅",
                                   "subject": None}], "", message, 0, {})
        self.assertEqual(self.found([1.0, 0.0, 0.0]), ["火锅"])
        stored = self.memory.list_items(ROOM)[0]
        self.assertEqual(stored["content"], "大家聊过重庆火锅")
        self.assertEqual(stored["embedding_model"], "embed")
        self.assertEqual(self.memory.search_keyword(ROOM, "重庆", 8)[0]["id"], items["火锅"]["id"])

    def test_a_broken_vector_is_skipped_without_being_reparsed(self):
        items = self.remember("火锅", "爬山")
        with self.store._connection() as db:
            db.execute("UPDATE memory_items SET embedding='[1, \"坏\"' WHERE id=?", (items["爬山"]["id"],))
        with patch("wxbot_framework.memory._parse_vector", wraps=memory_module._parse_vector) as parse:
            self.assertEqual(self.found([0.0, 1.0, 0.0]), [])
            self.assertEqual(self.found([1.0, 0.0, 0.0]), ["火锅"])
        self.assertEqual(parse.call_count, 2)

    def test_the_cache_drops_the_room_used_longest_ago_when_full(self):
        cache = VectorCache(limit=5)
        entry = lambda: ("stamp", [0.0, 0.0, 0.0], 1.0)
        cache.keep("甲群", {"a": entry()})
        cache.keep("乙群", {"b": entry()})
        self.assertEqual(set(cache.known("甲群")), set())
        self.assertEqual(set(cache.known("乙群")), {"b"})
        # 只剩一个会话时，再大也留着，不然每次都要重读。
        cache.keep("乙群", {"b": entry(), "c": entry(), "d": entry()})
        self.assertEqual(set(cache.known("乙群")), {"b", "c", "d"})

    def test_reply_embeds_the_start_of_the_query(self):
        self.remember("火锅")
        config = self.root / "memory.json"
        config.write_text(json.dumps({
            "base_url": "https://example.com/v1", "api_key": "secret", "model": "demo",
            "timeout_seconds": 20, "max_tokens": 200,
            "embedding": {"base_url": "https://example.com/v1", "api_key": "secret",
                          "model": "embed", "timeout_seconds": 8},
        }), encoding="utf-8")
        query = recall_query("当前这句" + "问" * 500, ["更早的闲聊"])
        with patch("wxbot_framework.memory.embed_texts", return_value=[[1.0, 0.0, 0.0]]) as embed:
            text = background_text(self.store, ROOM, [AMY], query, config)
        self.assertTrue(embed.call_args.args[1][0].startswith("当前这句"))
        self.assertEqual(len(embed.call_args.args[1][0]), 400)
        self.assertIn("大家聊过火锅", text)
