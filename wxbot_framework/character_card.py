"""从酒馆角色卡取出人设、开场白和世界书。不导入正则和脚本。"""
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
    """解析 PNG 的 chara 文本块，或酒馆 v2 / v1 JSON。"""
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
    return {
        "name": _card_name(body.get("name")),
        "prompt": _prompt(body),
        "greeting": _clip(body.get("first_mes"), MAX_GREETING),
        "world_book": _world_book(body.get("character_book")),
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
            text = info.get("chara") or info.get("ccv3") or ""
    except (UnidentifiedImageError, OSError, ValueError) as error:
        raise ValueError("这张图片里没有角色卡") from error
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("这张图片里没有角色卡")
    try:
        decoded = base64.b64decode(text, validate=False)
        payload = json.loads(decoded.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as error:
        raise ValueError("角色卡内容无法读取") from error
    if not isinstance(payload, dict):
        raise ValueError("角色卡内容无法读取")
    return payload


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


def _clip(value, limit):
    if not isinstance(value, str):
        return ""
    text = value.replace("\0", "").strip()
    return text[:limit]


def _prompt(body):
    parts = []
    for title, key in (("身份", "description"), ("性格", "personality"), ("场景", "scenario")):
        text = _clip(body.get(key), MAX_PROMPT)
        if text:
            parts.append(f"{title}\n{text}")
    return "\n\n".join(parts)[:MAX_PROMPT]


def _world_book(raw):
    entries = raw.get("entries") if isinstance(raw, dict) else raw
    if isinstance(entries, dict):
        entries = list(entries.values())
    if not isinstance(entries, list):
        return []
    result = []
    for item in entries:
        if len(result) >= MAX_WORLD_ENTRIES:
            break
        if not isinstance(item, dict):
            continue
        content = _clip(item.get("content"), MAX_WORLD_CONTENT)
        if not content:
            continue
        enabled = item.get("enabled", True)
        if enabled is None:
            enabled = not item.get("disable", False)
        if type(enabled) is not bool:
            enabled = True
        result.append({
            "keys": _keys(item),
            "content": content,
            "constant": item.get("constant") is True,
            "enabled": enabled,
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
