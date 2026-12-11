"""从酒馆角色卡取出人设、开场白和世界书。兼容 v1、v2 和 v3。不导入正则和脚本。"""
from __future__ import annotations

import base64
import json
import re
from io import BytesIO

from PIL import Image, UnidentifiedImageError

from .room_behavior import (MAX_GREETING, MAX_PROMPT, MAX_WORLD_CONTENT, MAX_WORLD_ENTRIES,
                            MAX_WORLD_KEY, MAX_WORLD_KEYS, PERSONALITY_NAME)

_DROP = re.compile(r"[^\u3400-\u4dbf\u4e00-\u9fffA-Za-z0-9_-]")


def parse_character_card(raw, filename=""):
    """解析 PNG 的 ccv3 / chara 文本块，或酒馆 v3、v2、v1 JSON。"""
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        raise ValueError("角色卡文件是空的")
    if len(raw) > 8 * 1024 * 1024:
        raise ValueError("角色卡不能超过 8MB")
    name = filename if isinstance(filename, str) else ""
    if raw.startswith(b"\x89PNG") or name.lower().endswith(".png"):
        payload = _png_card(bytes(raw))
    else:
        payload = _json_card(bytes(raw))
    body = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    if not isinstance(body, dict):
        raise ValueError("角色卡里没有人设")
    entries = _entries(body.get("character_book"))
    prompt = _prompt(body, entries)
    return {
        "name": _card_name(body.get("name") or payload.get("name")),
        "prompt": prompt,
        "greeting": _greeting(body.get("first_mes")),
        "world_book": _world_book(entries),
        "voice": "",
        "enabled": True,
    }


def _png_card(raw):
    try:
        with Image.open(BytesIO(raw)) as image:
            info = {}
            if isinstance(getattr(image, "text", None), dict):
                info.update(image.text)
            if isinstance(image.info, dict):
                info.update({key: value for key, value in image.info.items() if isinstance(value, str)})
            chunks = []
            for key in ("ccv3", "chara"):
                text = info.get(key) or ""
                if isinstance(text, bytes):
                    text = text.decode("utf-8", "replace")
                if isinstance(text, str) and text.strip():
                    chunks.append(text)
    except (UnidentifiedImageError, OSError, ValueError) as error:
        raise ValueError("这张图片里没有角色卡") from error
    payloads = [_decode_chunk(text) for text in chunks]
    payloads = [item for item in payloads if item is not None]
    if not payloads:
        raise ValueError("这张图片里没有角色卡")
    for payload in payloads:
        if payload.get("spec") == "chara_card_v3":
            return payload
    return payloads[0]


def _decode_chunk(text):
    try:
        decoded = base64.b64decode(text, validate=False)
        payload = json.loads(decoded.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _json_card(raw):
    try:
        payload = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("角色卡内容无法读取") from error
    if not isinstance(payload, dict):
        raise ValueError("角色卡内容无法读取")
    return payload


def _card_name(value):
    text = _DROP.sub("", value.strip() if isinstance(value, str) else "")[:16]
    if PERSONALITY_NAME.fullmatch(text or ""):
        return text
    return "导入角色"


_WRAP = re.compile(r"<([^\s<>]+_id\d+)>\s*(.*?)\s*</\1>", re.S)
_EJS = re.compile(r"<%[\s\S]*?%>")
_CODE_MACRO = re.compile(r"\{\{(?!user\}|char\}).*?\}\}")
_PLACEHOLDER = re.compile(r"<StatusPlaceHolderImpl\s*/>")


def _clean(value):
    """去掉世界书包装标签和脚本，留下能直接当人设读的正文。"""
    text = value.replace("\0", "") if isinstance(value, str) else ""
    text = _EJS.sub("", text)
    text = _CODE_MACRO.sub("", text)
    text = _PLACEHOLDER.sub("", text)
    previous = None
    while previous != text:
        previous = text
        text = _WRAP.sub(r"\2", text)
    lines = []
    for line in text.splitlines():
        if line.strip() in ("", "---"):
            if lines and lines[-1] != "":
                lines.append("")
            continue
        lines.append(line.rstrip())
    return "\n".join(lines).strip()


def _useful(text):
    return sum(1 for char in text if "\u4e00" <= char <= "\u9fff") >= 8


def _heading(item, name):
    raw = (item.get("comment") or item.get("name") or "人设").strip()
    raw = re.sub(r"_id\d+", "", raw)
    if name and raw.startswith(name + "_"):
        raw = raw[len(name) + 1:]
    raw = raw.replace("EJS", "").replace("_", "").strip()
    return raw or "人设"


def _rank(heading):
    order = ("速览", "总览", "基础", "档案", "性格", "调色盘", "二次解释", "世界观", "阶段")
    for index, key in enumerate(order):
        if key in heading:
            return index
    return len(order)


def _greeting(value):
    return _clean(value)[:MAX_GREETING]


def _clip(value, limit):
    return _clean(value)[:limit]


def _entries(raw):
    entries = raw.get("entries") if isinstance(raw, dict) else raw
    if isinstance(entries, dict):
        entries = list(entries.values())
    if not isinstance(entries, list):
        return []
    return [item for item in entries if isinstance(item, dict)]


def _order(item):
    value = item.get("insertion_order")
    return value if type(value) is int else 100


def _script(item, content):
    """变量脚本不是人设。"""
    title = f"{item.get('comment') or ''} {item.get('name') or ''}"
    blob = (title + "\n" + content[:300]).casefold()
    marks = ("mvu", "initvar", "变量更新", "变量输出", "变量初始化", "变量列表", "jsonpatch", "updatevariable")
    return any(mark in blob for mark in marks)


def _append(parts, title, text, limit):
    text = text.strip()
    if not text:
        return
    block = f"{title}\n{text}" if title else text
    current = len("\n\n".join(parts))
    room = limit - current - (2 if parts else 0)
    if room <= 0:
        return
    parts.append(block[:room])


def _prompt(body, entries):
    parts = []
    classic = []
    for title, key in (("身份", "description"), ("性格", "personality"), ("场景", "scenario")):
        text = _clip(body.get(key), MAX_PROMPT)
        if text:
            classic.append(text)
            _append(parts, title, text, MAX_PROMPT)
    for title, key in (("扮演", "system_prompt"), ("说话", "post_history_instructions"), ("对话示例", "mes_example")):
        _append(parts, title, _clip(body.get(key), MAX_PROMPT), MAX_PROMPT)
    if not any(classic):
        ranked = sorted(entries, key=lambda item: (_rank(_heading(item, _card_name(body.get("name")))), _order(item)))
        for item in ranked:
            content = _clip(item.get("content"), MAX_PROMPT)
            if not content or item.get("enabled", True) is False or item.get("constant") is not True:
                continue
            if _script(item, content) or not _useful(content):
                continue
            before = len(parts)
            _append(parts, _heading(item, _card_name(body.get("name"))), content, MAX_PROMPT)
            if len(parts) > before:
                item["_folded"] = True
    return "\n\n".join(parts)[:MAX_PROMPT]


def _enabled(item):
    enabled = item.get("enabled", True)
    if enabled is None:
        enabled = not item.get("disable", False)
    return True if type(enabled) is not bool else enabled


def _world_book(entries):
    result = []
    for item in entries:
        if len(result) >= MAX_WORLD_ENTRIES or item.get("_folded"):
            continue
        content = _clip(item.get("content"), MAX_WORLD_CONTENT)
        if not content or _script(item, content):
            continue
        result.append({
            "keys": _keys(item),
            "content": content,
            "constant": item.get("constant") is True,
            "enabled": _enabled(item),
        })
    return result


def _keys(item):
    raw = item.get("keys", item.get("key", ()))
    if isinstance(raw, str):
        raw = re.split(r"[,，]", raw)
    if not isinstance(raw, list):
        return []
    keys = []
    for value in raw:
        if not isinstance(value, str):
            continue
        text = value.replace("\0", "").strip()[:MAX_WORLD_KEY]
        if text and text not in keys:
            keys.append(text)
        if len(keys) >= MAX_WORLD_KEYS:
            break
    return keys
