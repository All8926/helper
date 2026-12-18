"""用当前表单里的地址和密钥试一次真实请求，确认模型配置能连通。"""
from __future__ import annotations

import math

from .llm import LLMError


def _kept_key(incoming, stored):
    """输入框留空表示沿用已保存的密钥；勾选清除则视为没有密钥。"""
    if not isinstance(incoming, dict):
        incoming = {}
    if incoming.get("clear_api_key") is True:
        return ""
    typed = incoming.get("api_key")
    if isinstance(typed, str) and typed.strip():
        return typed.strip()
    saved = stored.get("api_key") if isinstance(stored, dict) else ""
    return saved.strip() if isinstance(saved, str) else ""


def _cap_timeout(value, limit):
    if type(value) is bool or type(value) not in (int, float) or not math.isfinite(value):
        return value
    return min(float(value), limit)


def probe(kind, incoming, stored):
    """返回 {ok, message}。校验失败和接口失败都写在 message 里，不抛给页面。"""
    if not isinstance(incoming, dict):
        incoming = {}
    if not isinstance(stored, dict):
        stored = {}
    try:
        if kind == "memory":
            return _probe_memory(incoming, stored)
        message = {"llm": _probe_llm, "tts": _probe_tts, "decision": _probe_decision,
                   "phrase": _probe_phrase}[kind](incoming, stored)
    except KeyError:
        return {"ok": False, "message": "不支持的模型配置"}
    except (ValueError, LLMError) as error:
        return {"ok": False, "message": str(error)}
    except Exception as error:
        from .tts import TTSError
        if isinstance(error, TTSError):
            return {"ok": False, "message": str(error)}
        raise
    return {"ok": True, "message": message}


def _probe_llm(incoming, stored):
    from .llm import LLMClient
    payload = dict(incoming)
    payload["api_key"] = _kept_key(incoming, stored)
    payload["web_search"] = {"enabled": False}
    payload["vision"] = None
    payload["decision"] = None
    payload["timeout_seconds"] = _cap_timeout(payload.get("timeout_seconds", 20), 20)
    if type(payload.get("max_tokens")) is int and 128 <= payload["max_tokens"] <= 4096:
        payload["max_tokens"] = 128
    client = LLMClient(payload)
    client.chat("只回答 pong。", "ping", thinking=False)
    return "已连通"


def _probe_phrase(incoming, stored):
    from .llm import post_json
    from .phrase import merge_phrase
    draft = dict(stored)
    for key in ("base_url", "model", "timeout_seconds"):
        if key in incoming:
            draft[key] = incoming[key]
    draft["api_key"] = _kept_key(incoming, stored)
    draft["enabled"] = True
    options = merge_phrase({}, draft)
    if not options["base_url"] or not options["model"] or not options["api_key"]:
        raise ValueError("请填写接口地址、模型名和密钥")
    timeout = _cap_timeout(options["timeout_seconds"], 20)
    url = options["base_url"]
    if not url.endswith("/chat/completions"):
        url += "/chat/completions"
    result = post_json(url, {"model": options["model"], "max_tokens": 16,
                             "messages": [{"role": "user", "content": "ping"}]},
                       timeout, options["api_key"], label="战力口语")
    if not isinstance(result, dict) or not isinstance(result.get("choices"), list) or not result["choices"]:
        raise LLMError("战力口语响应格式不正确")
    return "已连通"


def _probe_decision(incoming, stored):
    from .decision import normalize_decision
    from .llm import post_json
    draft = dict(stored)
    for key in ("base_url", "model", "timeout_seconds", "fallback"):
        if key in incoming:
            draft[key] = incoming[key]
    draft["api_key"] = _kept_key(incoming, stored)
    draft["enabled"] = True
    options = normalize_decision(draft)
    if not options["base_url"] or not options["model"] or not options["api_key"]:
        raise ValueError("请填写决策地址、模型名和密钥")
    timeout = _cap_timeout(options["timeout_seconds"], 20)
    body = {"model": options["model"], "state": {"text": "ping"},
            "questions": {"speak": {"type": "noul", "instructions": "连通测试",
                                    "criteria": {"true": "是", "false": "否"}}}}
    result = post_json(options["base_url"], body, timeout, options["api_key"], label="决策模型")
    if not isinstance(result, dict) or not isinstance(result.get("answers"), dict):
        raise LLMError("决策模型响应格式不正确")
    return "已连通"


def _probe_tts(incoming, stored):
    from .tts import BreezeTTS, DoubaoTTS, FishTTS, TTSError, client_from_options
    payload = dict(stored)
    payload.update(incoming)
    payload["api_key"] = _kept_key(incoming, stored)
    payload["timeout_seconds"] = _cap_timeout(payload.get("timeout_seconds", 20), 20)
    client = client_from_options(payload)
    if isinstance(client, FishTTS):
        client._request("/model?self=true&page_size=1&page_number=1", limit=65536)
    elif isinstance(client, BreezeTTS):
        client._request("/v1/voices?voice_type=default&page=1&page_size=1", limit=65536)
    elif isinstance(client, DoubaoTTS):
        if not client.default_voice:
            raise TTSError("请先填写默认音色，再测试豆包语音")
        client.synthesize("嗨", client.default_voice)
    else:
        raise TTSError("不支持的语音服务")
    return "已连通"


def _probe_memory(incoming, stored):
    from .memory import embedding_ready, embed_texts, memory_ready, normalize_memory
    embedding_in = incoming.get("embedding") if isinstance(incoming.get("embedding"), dict) else {}
    embedding_stored = stored.get("embedding") if isinstance(stored.get("embedding"), dict) else {}
    embedding = dict(embedding_stored)
    for key in ("base_url", "model", "timeout_seconds"):
        if key in embedding_in:
            embedding[key] = embedding_in[key]
    embedding["api_key"] = _kept_key(
        {"api_key": embedding_in.get("api_key"), "clear_api_key": incoming.get("clear_embedding_api_key")},
        embedding_stored)
    raw = {
        "base_url": incoming.get("base_url", stored.get("base_url", "")),
        "model": incoming.get("model", stored.get("model", "")),
        "api_key": _kept_key(incoming, stored),
        "timeout_seconds": incoming.get("timeout_seconds", stored.get("timeout_seconds", 60)),
        "max_tokens": incoming.get("max_tokens", stored.get("max_tokens", 2000)),
        "embedding": embedding,
    }
    try:
        options = normalize_memory(raw)
    except ValueError as error:
        return {"ok": False, "message": str(error)}
    parts = []
    ok = True
    if not memory_ready(options):
        parts.append("整理对话：请填写地址、模型名和密钥")
        ok = False
    else:
        try:
            _probe_llm({"base_url": options["base_url"], "api_key": options["api_key"], "model": options["model"],
                        "timeout_seconds": options["timeout_seconds"], "max_tokens": options["max_tokens"],
                        "json_mode": True, "as_endpoint": True, "extra_body": {}}, {})
            parts.append("整理对话：已连通")
        except (ValueError, LLMError) as error:
            parts.append("整理对话：" + str(error))
            ok = False
    if not embedding_ready(options):
        parts.append("向量检索：未填写，已跳过")
    else:
        try:
            vectors = embed_texts(options, ["连通测试"])
            if not vectors or not vectors[0]:
                raise LLMError("向量接口没有返回向量")
            parts.append(f"向量检索：已连通，维度 {len(vectors[0])}")
        except (ValueError, LLMError, OSError) as error:
            parts.append("向量检索：" + str(error))
            ok = False
    return {"ok": ok, "message": "。".join(parts)}
