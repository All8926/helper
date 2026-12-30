"""按会话并行的插件：同一个会话按顺序，不同会话互不等待。不连接微信，也不调用模型。"""
import json
import logging
import tempfile
import threading
import time
import unittest
from pathlib import Path

from test_framework import MemoryBackend, wait_for
from wxbot_framework.backend import CAPABILITIES
from wxbot_framework.config import ConfigStore
from wxbot_framework.plugin_sources import PluginSources
from wxbot_framework.plugins import CallbackGate, ChatLanes, PluginManager
from wxbot_framework.sdk import Message, ServiceFacade

ROOT = Path(__file__).resolve().parent.parent
SCRATCH = ROOT / ".runtime/tests"
ROOM_A, ROOM_B, ROOM_C = "111@chatroom", "222@chatroom", "333@chatroom"

SOURCE = '''
import threading


class Plugin:
    """正文以「等」开头的消息会停住，直到测试放行这个会话。"""

    def __init__(self):
        self.lock = threading.Lock()
        self.seen, self.gates, self.unloaded = [], {}, False

    def gate(self, chat):
        with self.lock:
            return self.gates.setdefault(chat, threading.Event())

    def note(self, *event):
        with self.lock:
            self.seen.append(event)

    def on_message(self, message, ctx):
        self.note("start", message.chat_id, message.text)
        try:
            if message.text.startswith("等"):
                self.gate(message.chat_id).wait(20)
            if message.text == "炸":
                raise ValueError("模拟出错")
        finally:
            self.note("end", message.chat_id, message.text)

    def tick(self, params, ctx):
        self.note("tick", "", params["text"])
        return True

    def on_unload(self, ctx):
        self.unloaded = True
'''

ACTIONS = [{"id": "tick", "label": "报时", "method": "tick",
            "fields": [{"name": "text", "label": "内容", "type": "text", "required": True}]}]


class LaneFixture(unittest.TestCase):
    def setUp(self):
        self.previous_logging = logging.root.manager.disable
        logging.disable(logging.CRITICAL)
        SCRATCH.mkdir(parents=True, exist_ok=True)
        self.temporary = tempfile.TemporaryDirectory(dir=SCRATCH)
        self.root = Path(self.temporary.name).resolve()
        (self.root / "plugins").mkdir()
        self.path = self.root / "bot_config.json"
        self.path.write_text(json.dumps({"plugins": {}, "console": False, "members_config_file": None}),
                             encoding="utf-8")
        self.backend = MemoryBackend()
        self.service = ServiceFacade(text_delay={"enabled": False})
        self.service.bind(self.backend)
        self.manager = PluginManager(self.root / "plugins", ConfigStore(self.path), self.service, CAPABILITIES)
        self.sequence = 0

    def tearDown(self):
        for record in list(self.manager.records.values()):
            for chat in (ROOM_A, ROOM_B, ROOM_C):
                record.instance.gate(chat).set()
        self.manager.shutdown()
        self.service.close()
        self.temporary.cleanup()
        logging.disable(self.previous_logging)

    def load(self, name, concurrency=None):
        directory = self.root / "plugins" / name
        directory.mkdir(exist_ok=True)
        (directory / "__init__.py").write_text(SOURCE, encoding="utf-8")
        manifest = {"api": "v1", "requires": ["text.receive"], "scheduled_actions": ACTIONS}
        if concurrency is not None:
            manifest["concurrency"] = concurrency
        (directory / "plugin.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        self.manager.load_one(name)
        return self.manager.records[name]

    def send(self, chat, text):
        self.sequence += 1
        self.manager.dispatch(Message(text, chat, sender_id="wxid_member", is_group=True, sequence=self.sequence,
                                      session_id=self.backend.session_id))

    @staticmethod
    def events(record, kind, chat=None):
        with record.instance.lock:
            return [row[2] for row in record.instance.seen if row[0] == kind and (chat is None or row[1] == chat)]


class ChatConcurrencyTests(LaneFixture):
    def test_a_chat_waiting_on_the_model_does_not_hold_up_other_chats(self):
        record = self.load("lanes", "chat")
        self.send(ROOM_A, "等模型")
        wait_for(lambda: self.events(record, "start", ROOM_A) == ["等模型"])
        self.send(ROOM_B, "你好")
        self.send(ROOM_C, "在吗")
        wait_for(lambda: self.events(record, "end", ROOM_B) == ["你好"] and self.events(record, "end", ROOM_C) == ["在吗"])
        self.assertEqual(self.events(record, "end", ROOM_A), [])
        self.assertEqual(record.queue.unfinished_tasks, 1)
        record.instance.gate(ROOM_A).set()
        wait_for(lambda: record.queue.unfinished_tasks == 0)
        self.assertEqual((record.handled, record.errors, record.dropped), (3, 0, 0))

    def test_messages_in_one_chat_are_handled_one_at_a_time_in_order(self):
        record = self.load("lanes", "chat")
        self.send(ROOM_A, "等一")
        wait_for(lambda: self.events(record, "start", ROOM_A) == ["等一"])
        for text in ("二", "三", "四"):
            self.send(ROOM_A, text)
        self.send(ROOM_B, "别的群")
        wait_for(lambda: self.events(record, "end", ROOM_B) == ["别的群"])
        # 前一条没结束，这个群后面的都不开始。
        self.assertEqual(self.events(record, "start", ROOM_A), ["等一"])
        record.instance.gate(ROOM_A).set()
        wait_for(lambda: record.queue.unfinished_tasks == 0)
        with record.instance.lock:
            room_a = [(kind, text) for kind, chat, text in record.instance.seen if chat == ROOM_A]
        self.assertEqual(room_a, [(kind, text) for text in ("等一", "二", "三", "四") for kind in ("start", "end")])

    def test_plugins_without_the_setting_still_take_one_message_at_a_time(self):
        record = self.load("serial")
        self.assertIsNone(record.lanes)
        self.send(ROOM_A, "等模型")
        wait_for(lambda: self.events(record, "start") == ["等模型"])
        self.send(ROOM_B, "你好")
        time.sleep(0.3)
        self.assertEqual(self.events(record, "start"), ["等模型"])
        record.instance.gate(ROOM_A).set()
        wait_for(lambda: self.events(record, "end") == ["等模型", "你好"])

    def test_a_failing_callback_is_counted_and_the_chat_goes_on(self):
        record = self.load("lanes", "chat")
        for text in ("炸", "好的", "炸"):
            self.send(ROOM_A, text)
        wait_for(lambda: record.queue.unfinished_tasks == 0)
        self.assertEqual((record.handled, record.errors), (1, 2))
        self.assertEqual(record.last_error, "模拟出错")
        self.assertEqual(self.events(record, "end", ROOM_A), ["炸", "好的", "炸"])

    def test_scheduled_actions_run_while_a_chat_is_waiting(self):
        record = self.load("lanes", "chat")
        self.send(ROOM_A, "等模型")
        wait_for(lambda: self.events(record, "start", ROOM_A) == ["等模型"])
        began = time.monotonic()
        self.assertTrue(self.manager.run_scheduled("plugin.lanes.tick", {"text": "到点了"}, self.backend.session_id, []))
        self.assertLess(time.monotonic() - began, 1)
        self.assertEqual(self.events(record, "tick"), ["到点了"])

    def test_reload_is_refused_while_a_callback_runs_and_works_afterwards(self):
        record = self.load("lanes", "chat")
        self.send(ROOM_A, "等模型")
        wait_for(lambda: self.events(record, "start", ROOM_A) == ["等模型"])
        with self.assertRaisesRegex(RuntimeError, "正在处理消息"):
            self.manager.load_one("lanes")
        self.assertIs(self.manager.records["lanes"], record)
        self.assertTrue(record.active)
        # 等重载的那两秒里进来的消息没有丢，重载放弃后照常处理。
        self.send(ROOM_B, "你好")
        wait_for(lambda: self.events(record, "end", ROOM_B) == ["你好"])
        record.instance.gate(ROOM_A).set()
        wait_for(lambda: record.queue.unfinished_tasks == 0)
        self.manager.load_one("lanes")
        self.assertIsNot(self.manager.records["lanes"], record)
        wait_for(lambda: record.instance.unloaded)
        self.send(ROOM_A, "新实例")
        wait_for(lambda: self.events(self.manager.records["lanes"], "end", ROOM_A) == ["新实例"])
        self.assertEqual(self.events(record, "start", ROOM_A), ["等模型"])

    def test_resources_are_released_only_after_running_callbacks_return(self):
        record = self.load("lanes", "chat")
        self.send(ROOM_A, "等模型")
        wait_for(lambda: self.events(record, "start", ROOM_A) == ["等模型"])
        self.send(ROOM_A, "排在后面")
        record.deactivate(force=True)
        time.sleep(0.3)
        self.assertFalse(record.instance.unloaded)
        record.instance.gate(ROOM_A).set()
        wait_for(lambda: record.instance.unloaded)
        # 停用之后排着的消息不再交给插件。
        self.assertEqual(self.events(record, "start", ROOM_A), ["等模型"])
        self.assertEqual(record.queue.unfinished_tasks, 0)

    def test_unknown_concurrency_is_rejected(self):
        directory = self.root / "plugins" / "odd"
        directory.mkdir()
        (directory / "__init__.py").write_text(SOURCE, encoding="utf-8")
        (directory / "plugin.json").write_text(json.dumps({"api": "v1", "concurrency": "everything"}), encoding="utf-8")
        self.assertNotIn("odd", self.manager.discover())
        self.assertIn("concurrency", self.manager.load_errors["odd"])
        with self.assertRaisesRegex(ValueError, "concurrency"):
            PluginSources._manifest({"api": "v1", "concurrency": "everything"})
        PluginSources._manifest({"api": "v1", "concurrency": "chat"})
        PluginSources._manifest({"api": "v1"})

    def test_bundled_chat_plugins_run_per_chat(self):
        for name in ("mention_chat", "private_chat"):
            manifest = json.loads((ROOT / "plugins" / name / "plugin.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest.get("concurrency"), "chat", name)


class ChatLanesTests(unittest.TestCase):
    def setUp(self):
        self.lock = threading.Lock()
        self.started, self.finished, self.gates = [], [], {}

    def gate(self, chat):
        with self.lock:
            return self.gates.setdefault(chat, threading.Event())

    def handle(self, message):
        with self.lock:
            self.started.append(message.text)
        self.gate(message.chat_id).wait(20)
        with self.lock:
            self.finished.append(message.text)

    def lanes(self, **options):
        lanes = ChatLanes(self.handle, "demo", **options)
        self.addCleanup(lambda: [event.set() for event in list(self.gates.values())])
        return lanes

    def test_only_so_many_chats_run_at_once_and_the_rest_wait_their_turn(self):
        lanes = self.lanes(workers=2)
        for chat in ("甲群", "乙群", "丙群"):
            self.assertTrue(lanes.put(Message(chat + "的话", chat)))
        wait_for(lambda: len(self.started) == 2)
        time.sleep(0.2)
        self.assertEqual(sorted(self.started), ["乙群的话", "甲群的话"])
        self.gate("甲群").set()
        wait_for(lambda: "丙群的话" in self.started)
        for chat in ("乙群", "丙群"):
            self.gate(chat).set()
        lanes.drain()
        self.assertEqual(sorted(self.finished), ["丙群的话", "乙群的话", "甲群的话"])

    def test_a_busy_chat_takes_turns_with_the_others(self):
        lanes = self.lanes(workers=1)
        self.gate("乙群").set()
        for text in ("甲一", "甲二", "甲三"):
            lanes.put(Message(text, "甲群"))
        wait_for(lambda: self.started == ["甲一"])
        lanes.put(Message("乙一", "乙群"))
        self.gate("甲群").set()
        lanes.drain()
        # 只有一个线程时，乙群不用等甲群的三条全处理完。
        self.assertEqual(self.finished, ["甲一", "乙一", "甲二", "甲三"])

    def test_a_full_backlog_turns_new_messages_away(self):
        lanes = self.lanes(workers=1, capacity=2)
        self.assertTrue(lanes.put(Message("一", "甲群")))
        wait_for(lambda: self.started == ["一"])
        self.assertTrue(lanes.put(Message("二", "甲群")))
        self.assertTrue(lanes.put(Message("三", "乙群")))
        self.assertFalse(lanes.put(Message("四", "丙群")))
        for chat in ("甲群", "乙群"):
            self.gate(chat).set()
        lanes.drain()
        self.assertEqual(sorted(self.finished), ["一", "三", "二"])
        self.assertTrue(lanes.put(Message("五", "甲群")))
        lanes.drain()


class CallbackGateTests(unittest.TestCase):
    def test_closing_waits_for_callbacks_and_holds_new_ones_back(self):
        gate = CallbackGate()
        inside, leave, results = threading.Event(), threading.Event(), {}

        def callback():
            gate.enter()
            inside.set()
            leave.wait(10)
            gate.leave()

        worker = threading.Thread(target=callback, daemon=True)
        worker.start()
        self.assertTrue(inside.wait(3))
        self.assertFalse(gate.acquire(timeout=0))
        self.assertFalse(gate.acquire(timeout=0.05))
        # 没等到就放弃，之后新的回调照常进。
        self.assertTrue(gate.enter(0.05))
        gate.leave()
        closer = threading.Thread(target=lambda: results.update(closed=gate.acquire(timeout=5)), daemon=True)
        closer.start()
        time.sleep(0.1)
        late = threading.Thread(target=lambda: results.update(late=gate.enter(0.1)), daemon=True)
        late.start()
        late.join(3)
        self.assertIs(results["late"], False)
        leave.set()
        closer.join(3)
        self.assertIs(results["closed"], True)
        self.assertFalse(gate.enter(0.05))
        gate.release()
        self.assertTrue(gate.enter(0.05))
        gate.leave()

    def test_a_callback_can_close_the_gate_it_is_inside(self):
        gate = CallbackGate()
        self.assertTrue(gate.enter())
        self.assertTrue(gate.acquire(timeout=0))
        self.assertTrue(gate.enter(0))
        gate.leave()
        gate.release()
        gate.leave()
        self.assertTrue(gate.acquire(timeout=0))
        gate.release()


if __name__ == "__main__":
    unittest.main()
