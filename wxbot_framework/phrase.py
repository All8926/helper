"""战力查询的口语改写。先排好固定格式，再交给模型说成一句口语。不用人格提示词。"""
from __future__ import annotations

import json
import logging
from pathlib import Path

from .llm import LLMError, acceptable_url, post_json

DEFAULT_MODEL = "Doubao-Seed-2.0-mini"
ROLE = "战力口语"
_SYSTEM = (
    "下面是一段固定格式的战力结果。请改写成一句口语化的话语。"
    "英雄名、区名、三个地名和三个数字必须保留，不能改、不能漏、不能换算。括号用中文或英文都可以。"
    "不要用列表或标题。只输出这一句。"
)


def spoken_line(name, label, province, province_power, city, city_power, area, area_power):
    return (f"{name}在{label}，金标最低是{province} {province_power}，"
            f"银标最低是{city} {city_power}，铜标最低是{area} {area_power}。")


def card_text(name, label, province, province_power, city, city_power, area, area_power):
    return "\n".join((
        f"{name} {label}：",
        f"金标  {province}  {province_power}",
        f"银标  {city}  {city_power}",
        f"铜标  {area}  {area_power}",
    ))


def normalize_phrase(raw):
    """缺省等于关闭。启用时必须有地址、密钥和模型名。"""
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError("phrase 应为 JSON 对象")
    enabled = raw.get("enabled", False)
    if type(enabled) is not bool:
        raise ValueError("phrase.enabled 应为布尔值")
    base_url = raw.get("base_url", "")
    if not isinstance(base_url, str):
        raise ValueError("phrase.base_url 应为地址字符串")
    base_url = base_url.strip().rstrip("/")
    if enabled and not acceptable_url(base_url):
        raise ValueError("启用战力口语时，phrase.base_url 应为不含认证信息的 HTTPS 地址；本机回环地址可使用 HTTP")
    if base_url and not acceptable_url(base_url):
        raise ValueError("phrase.base_url 应为不含认证信息的 HTTPS 地址；本机回环地址可使用 HTTP")
    api_key = raw.get("api_key", "")
    if not isinstance(api_key, str) or len(api_key) > 1024 or any(ord(ch) < 32 for ch in api_key):
        raise ValueError("phrase.api_key 格式不正确")
    model = raw.get("model", DEFAULT_MODEL)
    if not isinstance(model, str) or len(model) > 200:
        raise ValueError("phrase.model 应为模型名")
    model = model.strip() or DEFAULT_MODEL
    if enabled and not api_key.strip():
        raise ValueError("启用战力口语时请填写 phrase.api_key")
    timeout = raw.get("timeout_seconds", 8)
    if type(timeout) is bool or type(timeout) not in (int, float) or timeout != timeout or not 1 <= timeout <= 30:
        raise ValueError("phrase.timeout_seconds 应为 1–30 秒")
    return {"enabled": enabled, "base_url": base_url, "api_key": api_key.strip(),
            "model": model, "timeout_seconds": int(timeout)}


def public_phrase(raw):
    try:
        value = normalize_phrase(raw)
    except ValueError:
        value = normalize_phrase(None)
        if isinstance(raw, dict) and isinstance(raw.get("api_key"), str):
            value["api_key"] = raw.get("api_key") or ""
    shown = {key: value[key] for key in ("enabled", "base_url", "model", "timeout_seconds")}
    shown["api_key_configured"] = bool(value.get("api_key"))
    shown["api_key"] = value.get("api_key") or ""
    return shown


def merge_phrase(stored, incoming):
    previous = stored if isinstance(stored, dict) else {}
    draft = dict(previous)
    if not isinstance(incoming, dict):
        raise ValueError("phrase 应为 JSON 对象")
    for key in ("enabled", "base_url", "model", "timeout_seconds"):
        if key in incoming:
            draft[key] = incoming[key]
    if incoming.get("clear_api_key") is True:
        draft["api_key"] = ""
    elif isinstance(incoming.get("api_key"), str) and incoming["api_key"].strip():
        draft["api_key"] = incoming["api_key"]
    elif "api_key" not in draft:
        draft["api_key"] = ""
    return normalize_phrase(draft)


def _load(path):
    if path is None:
        return normalize_phrase(None)
    file = Path(path)
    if not file.is_file():
        return normalize_phrase(None)
    try:
        return normalize_phrase(json.loads(file.read_text(encoding="utf-8-sig")))
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError):
        return normalize_phrase(None)


def _facts(name, label, province, province_power, city, city_power, area, area_power):
    return (name, label, province, city, area, str(province_power), str(city_power), str(area_power))


def _choice(result):
    try:
        choice = result["choices"][0]
    except (TypeError, KeyError, IndexError):
        return {}, None
    if not isinstance(choice, dict):
        return {}, None
    message = choice.get("message")
    finish = choice.get("finish_reason")
    return message if isinstance(message, dict) else {}, finish if isinstance(finish, str) else None


def _text_of(message):
    """取出最终正文。思考内容不算回答。"""
    content = message.get("content")
    if isinstance(content, str):
        return content.strip(), "string"
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
        return "\n".join(parts).strip(), "list"
    reasoning = message.get("reasoning_content") or message.get("reasoning")
    if content is None and isinstance(reasoning, str) and reasoning.strip():
        return "", "reasoning"
    return "", "empty" if content is None else type(content).__name__


def _preview(text):
    line = " ".join(text.split())
    if len(line) > 80:
        return line[:80] + "…"
    return line or "（空）"


def _fold_parens(text):
    return text.replace("（", "(").replace("）", ")")


def _reject_reason(text, kind, finish, facts):
    state = f"finish={finish or '无'}"
    if kind == "reasoning":
        return f"只有思考内容，没有最终正文，{state}"
    if not text:
        return f"正文为空（{kind}），{state}"
    if "\0" in text:
        return f"正文含有空字符，{state}"
    size = len(text.encode("utf-8"))
    if size > 1023:
        return f"正文过长（{size} 字节），{state}；模型原文：{_preview(text)}"
    folded = _fold_parens(text)
    missing = [item for item in facts if item and _fold_parens(item) not in folded]
    if missing:
        return f"缺少 {'、'.join(missing)}，{state}；模型原文：{_preview(text)}"
    return ""


def _endpoint(base_url):
    if base_url.endswith("/chat/completions"):
        return base_url
    return base_url + "/chat/completions"


def phrase_text(path, facts, usage=None, logger=None):
    """返回要发出的一句话。配置关闭、额度已满或改写不合格时用人话模板。"""
    log = logger or logging.getLogger("Phrase")
    name, label, province, city, area, gold, silver, bronze = facts
    plain = spoken_line(name, label, province, gold, city, silver, area, bronze)
    source = card_text(name, label, province, gold, city, silver, area, bronze)
    config = _load(path)
    if not config["enabled"]:
        return plain
    if usage is not None and usage.refusal():
        log.info("今日额度已满，战力查询未改写")
        return plain
    payload = {
        "model": config["model"],
        "temperature": 0.7,
        "max_tokens": 200,
        "messages": [
            {"role": "system", "content": _SYSTEM},
            {"role": "user", "content": source},
        ],
    }
    try:
        result = post_json(_endpoint(config["base_url"]), payload, config["timeout_seconds"],
                           config["api_key"], label=ROLE)
    except LLMError as error:
        log.info("战力口语改写未完成：%s", error)
        return plain
    if usage is not None:
        usage.record(result, config["model"], role=ROLE)
    message, finish = _choice(result)
    text, kind = _text_of(message)
    reason = _reject_reason(text, kind, finish, facts)
    if not reason:
        log.info("战力口语改写已采用")
        return text
    log.info("战力口语改写未采用：%s", reason)
    return plain
