"""用量账本按模型和每一次调用记下 token。断言只看 snapshot 和落盘文件。"""
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from wxbot_framework.token_usage import BEIJING, TokenUsage

DAY = datetime(2026, 12, 15, 9, 30, 45, tzinfo=BEIJING)


class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return DAY if tz is None else DAY.astimezone(tz)


class TokenUsageTests(unittest.TestCase):
    def setUp(self):
        self.clock = patch("wxbot_framework.token_usage.datetime", Clock)
        self.clock.start()
        self.addCleanup(self.clock.stop)
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "token_usage.json"
        self.book = TokenUsage(self.path)

    def usage(self, prompt, completion):
        return {"usage": {"prompt_tokens": prompt, "completion_tokens": completion,
                          "total_tokens": prompt + completion}}

    def today(self):
        return self.book.snapshot()["days"][0]

    def stored_today(self):
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        return raw["days"][DAY.date().isoformat()]

    def test_counted_models_sum_to_the_day_and_list_newest_first(self):
        self.book.record(self.usage(10, 2), "beta")
        self.book.record(self.usage(3, 4), "alpha")
        snap = self.book.snapshot()
        self.assertEqual(snap["prompt"], 13)
        self.assertEqual(snap["completion"], 6)
        self.assertEqual(snap["total"], 19)
        self.assertEqual(snap["calls"], 2)
        day = snap["days"][0]
        self.assertEqual(day["total"], sum(row["total"] for row in day["models"]))
        self.assertEqual([row["model"] for row in day["models"]], ["beta", "alpha"])
        self.assertEqual(day["models"][0]["total"], 12)
        self.assertEqual(day["models"][0]["role"], "对话")
        self.assertEqual(day["models"][1]["total"], 7)
        self.assertEqual([row["model"] for row in day["entries"]], ["alpha", "beta"])
        first = day["entries"][0]
        self.assertEqual(first["at"], "09:30:45")
        self.assertEqual(first["model"], "alpha")
        self.assertEqual((first["prompt"], first["completion"], first["total"]), (3, 4, 7))
        self.assertEqual([row["model"] for row in self.stored_today()["entries"]], ["beta", "alpha"])

    def test_missing_usage_marks_the_day_the_model_and_the_entry(self):
        self.book.record({"id": "no-usage"}, "gpt")
        snap = self.book.snapshot()
        self.assertEqual(snap["unreported"], 1)
        self.assertEqual(snap["calls"], 1)
        self.assertEqual(snap["total"], 0)
        day = snap["days"][0]
        self.assertEqual(day["unreported"], 1)
        model = day["models"][0]
        self.assertEqual(model["model"], "gpt")
        self.assertEqual(model["unreported"], 1)
        self.assertEqual(model["calls"], 1)
        entry = day["entries"][0]
        self.assertEqual(entry["at"], "09:30:45")
        self.assertEqual(entry["model"], "gpt")
        self.assertTrue(entry["unreported"])
        self.assertNotIn("prompt", entry)
        self.assertNotIn("completion", entry)
        self.assertNotIn("total", entry)

    def test_same_model_with_two_roles_both_count_toward_today(self):
        self.book.record(self.usage(5, 1), "same", role="对话")
        self.book.record(self.usage(30, 2), "same", role="记忆")
        snap = self.book.snapshot()
        self.assertEqual(snap["prompt"], 35)
        self.assertEqual(snap["calls"], 2)
        self.assertEqual(snap["total"], 38)
        day = snap["days"][0]
        self.assertEqual([(row["role"], row["model"], row["total"]) for row in day["models"]],
                         [("记忆", "same", 32), ("对话", "same", 6)])
        self.assertEqual([row["role"] for row in day["entries"]], ["记忆", "对话"])

    def test_old_day_with_only_counters_still_snapshots(self):
        self.path.write_text(json.dumps({
            "limit": 100,
            "call_limit": 3,
            "days": {"2026-12-15": {"prompt": 4, "completion": 6, "total": 10, "calls": 2, "unreported": 1}},
        }), encoding="utf-8")
        snap = self.book.snapshot()
        self.assertEqual(snap["limit"], 100)
        self.assertEqual(snap["call_limit"], 3)
        self.assertEqual(snap["today"], "2026-12-15")
        self.assertEqual(snap["prompt"], 4)
        self.assertEqual(snap["completion"], 6)
        self.assertEqual(snap["total"], 10)
        self.assertEqual(snap["calls"], 2)
        self.assertEqual(snap["unreported"], 1)
        self.assertFalse(snap["reached"])
        self.assertFalse(snap["calls_reached"])
        day = snap["days"][0]
        self.assertEqual(day["day"], "2026-12-15")
        self.assertEqual(day["prompt"], 4)
        self.assertEqual(day["models"], [])
        self.assertEqual(day["entries"], [])
        self.assertFalse(day["entries_trimmed"])

    def test_the_501st_call_drops_the_oldest_entry_and_keeps_the_model_count(self):
        for index in range(1, 502):
            self.book.record(self.usage(index, 0), "gpt")
        day = self.today()
        prompts = [row["prompt"] for row in day["entries"]]
        self.assertTrue(day["entries_trimmed"])
        self.assertEqual(len(day["entries"]), 500)
        self.assertEqual(prompts[0], 501)
        self.assertEqual(prompts[-1], 2)
        self.assertNotIn(1, prompts)
        self.assertEqual(day["models"][0]["model"], "gpt")
        self.assertEqual(day["models"][0]["calls"], 501)
        self.assertEqual(day["models"][0]["prompt"], 501 * 502 // 2)
        self.assertEqual(day["calls"], 501)
        stored = self.stored_today()
        self.assertTrue(stored["entries_trimmed"])
        self.assertEqual(len(stored["entries"]), 500)
        self.assertEqual(stored["entries"][0]["prompt"], 2)
        self.assertEqual(stored["entries"][-1]["prompt"], 501)
        self.assertEqual(stored["models"][0]["calls"], 501)

    def test_set_limits_keeps_entries(self):
        self.book.record(self.usage(4, 6), "gpt")
        self.book.set_limits(50, 4)
        snap = self.book.snapshot()
        self.assertEqual(snap["limit"], 50)
        self.assertEqual(snap["call_limit"], 4)
        entry = snap["days"][0]["entries"][0]
        self.assertEqual(entry["model"], "gpt")
        self.assertEqual(entry["total"], 10)
        stored = self.stored_today()
        self.assertEqual(stored["entries"][0]["model"], "gpt")
        self.assertEqual(stored["models"][0]["model"], "gpt")
        self.assertEqual(stored["entries"][0]["total"], 10)

    def test_model_names_are_cleaned_before_they_are_stored(self):
        self.book.record(self.usage(2, 2), "  gpt\x00\n4  ")
        self.book.record(self.usage(1, 1), " \n\t ")
        self.book.record(self.usage(1, 1), "m" * 90)
        day = self.today()
        self.assertEqual(day["total"], 8)
        self.assertEqual(day["calls"], 3)
        self.assertEqual([row["model"] for row in day["models"]], ["gpt 4", "m" * 80, "未知模型"])

    def test_bad_details_are_skipped_and_a_bad_day_is_dropped(self):
        self.path.write_text(json.dumps({
            "limit": 0,
            "call_limit": 0,
            "days": {
                "2026-12-15": {
                    "prompt": 4, "completion": 1, "total": 5, "calls": 2, "unreported": 0,
                    "models": [
                        {"model": "ok", "counted": True, "prompt": 4, "completion": 1,
                         "total": 5, "calls": 2, "unreported": 0},
                        {"model": "", "counted": True, "prompt": 1, "completion": 0,
                         "total": 1, "calls": 1, "unreported": 0},
                        "bad",
                    ],
                    "entries": [
                        {"at": "09:00:00", "model": "ok", "counted": True, "prompt": 4, "completion": 1, "total": 5},
                        {"at": "99:00:00", "model": "ok", "counted": True, "prompt": 1, "completion": 0, "total": 1},
                        {"at": "08:00:00", "model": "ok", "counted": True, "unreported": True, "total": 3},
                    ],
                },
                "2026-12-14": {
                    "prompt": "nope", "completion": 0, "total": 0, "calls": 1, "unreported": 0,
                    "models": [{"model": "ghost", "counted": True, "prompt": 9, "completion": 0,
                                "total": 9, "calls": 1, "unreported": 0}],
                },
                "2026-12-13": {
                    "prompt": 2, "completion": 2, "total": 4, "calls": 1, "unreported": 0,
                    "models": "nope",
                    "entries": "nope",
                },
            },
        }), encoding="utf-8")
        days = {row["day"]: row for row in self.book.snapshot()["days"]}
        self.assertEqual(set(days), {"2026-12-15", "2026-12-13"})
        self.assertEqual([row["model"] for row in days["2026-12-15"]["models"]], ["ok"])
        self.assertEqual(days["2026-12-15"]["models"][0]["role"], "未分类")
        self.assertEqual(days["2026-12-15"]["entries"][0]["role"], "未分类")
        self.assertEqual([row["at"] for row in days["2026-12-15"]["entries"]], ["09:00:00"])
        self.assertEqual(days["2026-12-15"]["prompt"], 4)
        self.assertEqual(days["2026-12-13"]["models"], [])
        self.assertEqual(days["2026-12-13"]["entries"], [])
        self.assertEqual(days["2026-12-13"]["total"], 4)
        self.assertNotIn("ghost", json.dumps(self.book.snapshot(), ensure_ascii=False))
