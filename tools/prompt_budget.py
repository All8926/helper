"""Measure one reply prompt and one memory-keeper call, in characters.

The unit is the exact text the assembler would send. Run-to-run spread is 0.
Token bills move with this number for Chinese text. This script does not call a model.
"""
from __future__ import annotations

import json
from pathlib import Path

from wxbot_framework.character_card import parse_character_card
from wxbot_framework.chat_tools import search_history_tool
from wxbot_framework.dialogue import attach_output_format, context_note, merge_system
from wxbot_framework.memory import (
    AGENT_SYSTEM,
    ARCHIVE_CHARS,
    ARCHIVE_ITEMS,
    BATCH_CHARS,
    CORE_CHARS,
    KEEPER_PREVIEW,
    PROMPT_CHARS,
    PROMPT_LINES,
    SUMMARY_CHARS,
    render_background,
)
from wxbot_framework.room_behavior import constant_lore
from wxbot_framework.personality import PersonalityState, system_with_personality

ROOT = Path(__file__).resolve().parents[1]
CARDS = ROOT / "docs" / "juese"
GLOBAL = "只回眼前这个人。"


def _chars(value):
    return len(value or "")


def _split_persona(prompt):
    text = prompt or ""
    keys = ("【性格】", "【场景】", "【对话示例】")
    found = [(text.find(key), key) for key in keys if key in text]
    found.sort()
    sections = {key: 0 for key in keys}
    if not found:
        sections["description"] = _chars(text)
        return sections
    sections["description"] = found[0][0]
    for index, (pos, key) in enumerate(found):
        end = found[index + 1][0] if index + 1 < len(found) else len(text)
        sections[key] = end - pos
    return sections


def _memory(fill):
    if fill == "empty":
        return ""
    summary = "上周约好周五交方案，对方负责提纲。"
    resident = [{"title": "称呼", "content": "对方让我叫他老周。", "subject": "wx"}]
    related = [{"title": "2026-12-01 方案", "content": "老周说先写提纲再对数据。", "subject": "wx"}]
    if fill == "full":
        summary = ("对方在赶一个周五要交的方案，提纲还没写完。" * 40)[:SUMMARY_CHARS]
        resident = [{"title": "偏好", "content": "短" * (CORE_CHARS - 2), "subject": "wx"}]
        related = [{"title": "日记", "content": "记" * max(0, ARCHIVE_CHARS - 2), "subject": "wx"}]
    return render_background(summary, resident[:ARCHIVE_ITEMS], related[:ARCHIVE_ITEMS], {"wx": "老周"})


def _history(lines, width):
    turns = []
    used = 0
    for index in range(lines):
        body = f"第{index}句" + "啊" * width
        piece = f"[12:0{index % 10}] 老周：{body}"
        if turns and used + len(piece) > PROMPT_CHARS:
            break
        if len(turns) >= PROMPT_LINES:
            break
        role = "assistant" if index % 5 == 4 else "user"
        turns.append({"role": role, "content": piece})
        used += len(piece)
    turns.append({"role": "user", "content": "[16:05] 老周：今天还赶得上吗"})
    return attach_output_format(turns)


def _tool_chars():
    spec = search_history_tool(None, "room@chatroom").spec()
    return _chars(json.dumps(spec, ensure_ascii=False))


def assemble(card, *, memory="light", history_lines=12, history_width=12, world=""):
    name = "默认" if card is None else card["name"]
    state = PersonalityState("room@chatroom", name, 1)
    prompts = None if card is None else {name: card["prompt"]}
    card_system = "" if card is None else card.get("system_prompt") or ""
    note = context_note("2026-12-14", speaker="老周", background=_memory(memory), world=world)
    system = system_with_personality(
        merge_system(GLOBAL, note), state, prompts, plain=True, card_system=card_system)
    turns = _history(history_lines, history_width)
    history_chars = sum(_chars(turn["content"]) if isinstance(turn["content"], str) else 0 for turn in turns)
    return {
        "system_chars": _chars(system),
        "history_chars": history_chars,
        "tool_chars": _tool_chars(),
        "total_chars": _chars(system) + history_chars + _tool_chars(),
        "system": system,
    }


def card_row(path):
    parsed = parse_character_card(path.read_bytes(), path.name)
    parts = _split_persona(parsed["prompt"])
    world = parsed["world_book"]
    constant = sum(_chars(item["content"]) for item in world if item.get("constant") and item.get("enabled", True))
    keyword = sum(_chars(item["content"]) for item in world if not item.get("constant") and item.get("enabled", True))
    return parsed, {
        "file": path.name,
        "name": parsed["name"],
        "prompt_chars": _chars(parsed["prompt"]),
        "system_prompt_chars": _chars(parsed["system_prompt"]),
        "sections": parts,
        "world_entries": len(world),
        "world_constant_chars": constant,
        "world_keyword_chars": keyword,
        "greeting_chars": _chars(parsed["greeting"]),
    }


def worker_chars():
    user = BATCH_CHARS + SUMMARY_CHARS + CORE_CHARS + 8 * KEEPER_PREVIEW
    return {
        "calls": 1,
        "chars": _chars(AGENT_SYSTEM) + user,
        "note": "一次调用。related 按预览上限估 8 条。更短的日记不会被截。",
    }


def main():
    rows = []
    parsed_by_name = {}
    for path in sorted(CARDS.glob("*.json")):
        parsed, row = card_row(path)
        parsed_by_name[path.name] = parsed
        rows.append(row)
    bare = assemble(None, memory="empty", history_lines=PROMPT_LINES, history_width=80)
    scenarios = {"bare_same_history": {key: bare[key] for key in ("system_chars", "history_chars", "tool_chars", "total_chars")}}
    for filename in ("毒舌.json", "甜妹.json", "小机003.json", "小机001.json", "代练代肝（沈拾柒）_V2.json"):
        card = parsed_by_name.get(filename)
        if card is None:
            continue
        world = constant_lore(card["world_book"])
        for memory in ("empty", "light", "full"):
            built = assemble(card, memory=memory, history_lines=PROMPT_LINES, history_width=80, world=world)
            scenarios[f"{filename}:{memory}"] = {
                key: built[key] for key in ("system_chars", "history_chars", "tool_chars", "total_chars")
            }
    # Show where the 毒舌 system text goes, so a cut can name its section.
    dushe = assemble(parsed_by_name.get("毒舌.json"), memory="light", history_lines=PROMPT_LINES, history_width=40)
    text = dushe["system"]
    markers = ("【对话示例】", "【参考背景", "核心印象", "不调用工具就直接发出", "【发送格式】", "只回眼前这个人")
    present = {marker: marker in text for marker in markers}
    report = {
        "unit": "characters",
        "runs": 1,
        "spread": 0,
        "cards": rows,
        "scenarios": scenarios,
        "dushe_markers_in_system": present,
        "worker": worker_chars(),
        "limits": {
            "PROMPT_CHARS": PROMPT_CHARS,
            "PROMPT_LINES": PROMPT_LINES,
            "SUMMARY_CHARS": SUMMARY_CHARS,
            "CORE_CHARS": CORE_CHARS,
            "ARCHIVE_CHARS": ARCHIVE_CHARS,
            "BATCH_CHARS": BATCH_CHARS,
        },
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
