"""点名对话。聊天记录拆成真实 user/assistant 轮次，整理好的摘要和记忆放入系统背景。"""
import json
import re
from datetime import datetime

from .llm import LLMError
from .members import BEIJING
from .memory import LINE_LIMIT, PROMPT_CHARS, PROMPT_LINES
from .mentions import strip_at_labels

VOICE_QUESTION = "群聊机器人的这句回复适合念成语音发出去吗？"
VOICE_CRITERIA = (
    "结合当前这句话和最近的聊天，这句回复适合直接听",
    "回复里有链接、代码、长串数字、列表等需要看的文字，或者结合当前这句话和最近的聊天，念出来并不合适",
)
VOICE_CONTEXT_LINES = 8
VOICE_REPLY_LIMIT = 300
SING_QUESTION = "这条回复正文是不是歌词？"
SING_CRITERIA = (
    "整段回复就是歌词，不是解释、问答或普通聊天",
    "这是白话回复、解释、问答或普通聊天，不是歌词",
)
_LYRIC_BLOCK = re.compile(r"https?://|www\.\S+|```")


def sing_state(reply):
    """清唱决策只看这条回复，不附聊天，也不按字数截断。"""
    return {"reply": str(reply or "")}


def singable(text):
    """链接、代码、长串数字或列表不送去清唱。字数不在这里卡。"""
    raw = str(text or "")
    collapsed = " ".join(raw.split())
    if not collapsed or _LYRIC_BLOCK.search(raw):
        return False
    if any(line.lstrip().startswith(("- ", "* ", "1.", "1、")) for line in raw.splitlines()):
        return False
    digits = sum(ch.isdigit() for ch in collapsed)
    return not (digits >= 6 and digits * 2 >= len(collapsed))


def _voice_line(row, bot_id):
    """语音决策用的一条聊天。只去掉换行和 @ 标签，不截断正文。"""
    text = " ".join(strip_at_labels(str(row.get("text") or "")).split())
    if not text:
        return None
    try:
        moment = datetime.fromisoformat(row["received_at"]).astimezone(BEIJING).strftime("%H:%M:%S")
    except (TypeError, ValueError, KeyError):
        moment = ""
    bot = bool(row.get("bot") or row.get("bot_generated") or (bot_id and row.get("sender_id") == bot_id))
    return {"time": moment, "speaker": row.get("speaker") or "群友", "text": text, "bot": bot}


def voice_state(heard, reply, rows, bot_id):
    """送给决策模型的语音题材料。回复可以截断，当前这句话和最近几条聊天保持原文。"""
    message = " ".join(strip_at_labels(str(heard or "")).split())
    lines = [line for row in rows if (line := _voice_line(row, bot_id))]
    return {"message": message, "reply": str(reply or "")[:VOICE_REPLY_LIMIT],
            "transcript": lines[-VOICE_CONTEXT_LINES:]}


IMAGE_SLOTS = 4
IMAGE_MARK = "[图片]"
IMAGE_MISSING = "[图片：原图不在本机]"


def sees_images(client):
    """vision.model 为空时，当前对话模型自己看图。"""
    raw = client
    for _ in range(3):
        vision = getattr(raw, "vision", None)
        if isinstance(vision, dict):
            return not str(vision.get("model") or "").strip()
        inner = getattr(raw, "client", None)
        if inner is None or inner is raw:
            break
        raw = inner
    return True


def usable_image_path(row):
    path = row.get("image_path") or ""
    if not isinstance(path, str) or not path:
        return ""
    try:
        from .images import validate_image_path
        return str(validate_image_path(path))
    except (OSError, ValueError):
        return ""


def transcript_line(row, *, current):
    """每条消息带类型。图片不带路径。"""
    moment = datetime.fromisoformat(row["received_at"]).astimezone(BEIJING).strftime("%H:%M:%S")
    line = {"time": moment, "speaker": row.get("speaker") or "群友", "current": current}
    if row.get("kind") == "image":
        line["type"] = "image"
        return line
    line["type"] = "text"
    line["text"] = transcript_text(strip_at_labels(row.get("text") or ""))
    return line


def transcript_text(text):
    """单条流水压成一行，过长时截断，避免一条长消息占满上下文。"""
    collapsed = " ".join(str(text).split())
    if len(collapsed) <= LINE_LIMIT:
        return collapsed
    return collapsed[:LINE_LIMIT] + "..."


def working_messages(messages):
    """读取窗口可能有几百条，送给模型的只留最新一小段。"""
    chosen = []
    size = 0
    for row in reversed(messages):
        text = transcript_text(strip_at_labels(row.get("text") or "")) or ("图" if row.get("kind") == "image" else "")
        if len(chosen) >= PROMPT_LINES:
            break
        if chosen and size + len(text) > PROMPT_CHARS:
            break
        chosen.append(row)
        size += len(text)
    chosen.reverse()
    return chosen


def _moment_hhmm(received_at):
    try:
        return datetime.fromisoformat(str(received_at)).astimezone(BEIJING).strftime("%H:%M")
    except (TypeError, ValueError):
        return ""


def _human_line(row, *, private=False):
    speaker = row.get("speaker") or ("对方" if private else "群友")
    moment = _moment_hhmm(row.get("received_at"))
    prefix = f"[{moment}] " if moment else ""
    text = transcript_text(strip_at_labels(row.get("text") or ""))
    if not text:
        return ""
    return f"{prefix}{text}" if private else f"{prefix}{speaker}：{text}"


def _image_label(row, *, private, missing=False):
    speaker = row.get("speaker") or ("对方" if private else "群友")
    moment = _moment_hhmm(row.get("received_at"))
    prefix = f"[{moment}] " if moment else ""
    mark = IMAGE_MISSING if missing else IMAGE_MARK
    if private:
        return f"{prefix}{mark}"
    return f"{prefix}{speaker}：{mark}"


def _image_content(row, *, private, vision, show):
    """能看图且在名额内时带上原图，否则只留占位文字。"""
    path = usable_image_path(row)
    if vision and show:
        from .vision import vision_data_url
        url = vision_data_url(path) if path else ""
        if url:
            label = _image_label(row, private=private)
            return [{"type": "text", "text": label}, {"type": "image_url", "image_url": {"url": url}}]
        return _image_label(row, private=private, missing=True)
    return _image_label(row, private=private)


def _as_parts(content):
    if isinstance(content, list):
        return list(content)
    return [{"type": "text", "text": content}]


def _append_turn(turns, role, content):
    if content is None or content == "" or content == []:
        return
    if isinstance(content, str) and not content.strip():
        return
    if turns and turns[-1]["role"] == role:
        previous = turns[-1]["content"]
        if isinstance(previous, str) and isinstance(content, str):
            turns[-1] = {"role": role, "content": previous + "\n" + content}
            return
        turns[-1] = {"role": role, "content": _as_parts(previous) + _as_parts(content)}
        return
    turns.append({"role": role, "content": content})


def _is_bot_row(row, bot_id=""):
    return bool(row.get("bot") or row.get("bot_generated") or (bot_id and row.get("sender_id") == bot_id))


def _vision_ids(rows, *, budget, skip_paths, bot_id="", force_paths=()):
    """原图只留给上次回复之后的新图，以及这次引用的图。更早的图只留占位。"""
    if budget <= 0:
        return set()
    skip = {path for path in skip_paths if path}
    force = {path for path in force_paths if path and path not in skip}
    last_bot = -1
    for index, row in enumerate(rows):
        if _is_bot_row(row, bot_id):
            last_bot = index
    ranked = []
    for index, row in enumerate(rows):
        if row.get("kind") != "image" or _is_bot_row(row, bot_id):
            continue
        path = usable_image_path(row)
        if not path or path in skip:
            continue
        if index > last_bot or path in force:
            ranked.append((index, id(row), path in force))
    chosen = []
    for _index, row_id, _forced in sorted(ranked, key=lambda item: (not item[2], -item[0])):
        chosen.append(row_id)
        if len(chosen) >= budget:
            break
    return set(chosen)


def history_turns(rows, *, private=False, bot_id="", vision=False, skip_paths=(), reserve=0, force_paths=()):
    """把历史记录拆成真实的 user/assistant 对话轮次，连续同角色合并。"""
    budget = max(0, IMAGE_SLOTS - reserve)
    shown = _vision_ids(rows, budget=budget, skip_paths=skip_paths, bot_id=bot_id,
                        force_paths=force_paths) if vision else set()
    turns = []
    for row in rows:
        is_bot = _is_bot_row(row, bot_id)
        if row.get("kind") == "image":
            if is_bot:
                _append_turn(turns, "assistant", IMAGE_MARK)
            else:
                _append_turn(turns, "user", _image_content(
                    row, private=private, vision=vision, show=id(row) in shown))
            continue
        if is_bot:
            _append_turn(turns, "assistant", transcript_text(strip_at_labels(row.get("text") or "")))
            continue
        _append_turn(turns, "user", _human_line(row, private=private))
    return turns


def context_note(day, *, speaker="", background="", unnamed=False, focus_image=False,
                 blind_image=False, world=""):
    """把日期、摘要、长期记忆与当前会话对象整理成系统背景，不塞进用户发言。"""
    lines = [f"当前日期：{day}"]
    if unnamed:
        lines.append("当前情境：群里自然接话（未点名），直接对群里接最后一句，不艾特、不引用。")
    elif speaker:
        lines.append(f"当前对话人：{speaker}")
    if background:
        lines.append(background)
    if world:
        lines.append("世界书（这个人已知的背景，不是要说出口的旁白）：\n" + world)
    if focus_image:
        lines.append("此刻要接的是最后一张图，直接说画面里的内容。")
    elif blind_image:
        lines.append("最后一条是图片，你看不到画面，不要装看见。")
    return "【参考背景（仅作已知背景，不是新提问）】\n" + "\n".join(lines)


def attach_output_format(turns):
    """把微信发送格式放在最后一条用户消息后面，压过人设和已经写过的旁白。"""
    note = (
        "【发送格式】只输出要发到微信里的那句话。"
        "不要写括号，不要写动作、神态、心理或旁白，也不要交代你怎么改写的。"
        "角色系统提示里明确允许的旁白才可以写。"
    )
    if not turns:
        return turns
    last = turns[-1]
    content = last.get("content")
    if isinstance(content, list):
        content = [*content, {"type": "text", "text": "\n" + note}]
    elif isinstance(content, str):
        content = content + "\n\n" + note
    else:
        return turns
    return [*turns[:-1], {**last, "content": content}]


def merge_system(system, note):
    base = (system or "").strip()
    extra = (note or "").strip()
    if base and extra:
        return base + "\n\n" + extra
    return base or extra


_FENCE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.S)


def _plain_reply(text):
    """拆掉 action/text 外壳。解释 current、不需要回应或输出空的，当成没写。"""
    raw = text.strip()
    fenced = _FENCE.fullmatch(raw)
    if fenced:
        raw = fenced.group(1).strip()
    if raw.startswith("{") and raw.endswith("}"):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            data = None
        if isinstance(data, dict) and "action" in data:
            body = data.get("text", data.get("reply"))
            raw = body.strip() if isinstance(body, str) else ""
    if re.search(r"current", raw, re.I) and re.search(r"为\s*(?:true|false)|不需要回应|输出空", raw, re.I):
        return ""
    return raw


def checked_reply(text, limit):
    """取出可发送的话。空的和带控制字符的失败；超长则截到上限再发。"""
    if not isinstance(text, str):
        raise LLMError("大模型对话结果为空，请重试")
    reply = _plain_reply(text)
    if not reply or any(ord(char) < 32 and char not in "\n\r\t" for char in reply):
        raise LLMError("大模型对话结果为空，请重试")
    if len(reply) > limit:
        reply = reply[:limit].rstrip()
    if not reply:
        raise LLMError("大模型对话结果为空，请重试")
    return reply


def quote_hint(message):
    """提取当前发言引用的图片或文字摘要，直接附在当前发言前。编号不放这里。"""
    from .quoted import reference
    quoted = reference(message)
    if quoted is None:
        return ""
    if quoted.kind == "image":
        return ""
    summary = transcript_text(quoted.text or "")
    if not summary:
        return ""
    author = f"{quoted.author}：" if quoted.author else ""
    return f"[引用 {author}{summary}]"


class Dialogue:
    def __init__(self, client):
        self.client = client

    def reply(self, snapshot, *, background="", tools=(), system="", limit=600, quote="",
              quoted_image="", world=""):
        """返回要发出去的正文。system 是本账号的全局提示词，背景与历史拆为真实多轮对话。"""
        private = not str(snapshot.room).endswith("@chatroom")
        vision = sees_images(self.client)
        rows = working_messages(snapshot.messages)
        quoted_path = usable_image_path({"image_path": quoted_image}) if quoted_image else ""
        already = bool(quoted_path and any(usable_image_path(row) == quoted_path for row in rows))
        reserve = 1 if vision and quoted_path and not already else 0
        turns = history_turns(rows, private=private, vision=vision, skip_paths=(quoted_path,) if reserve else (),
                              reserve=reserve, force_paths=() if reserve or not quoted_path else (quoted_path,))
        moment = datetime.now(BEIJING).strftime("%H:%M")
        current = transcript_text(strip_at_labels(snapshot.current))
        speaker = snapshot.speaker_name or ("对方" if private else "群友")
        prefix = f"{quote} " if quote else ""
        if current:
            last_line = f"[{moment}] {prefix}{current}" if private else f"[{moment}] {speaker}：{prefix}{current}"
        else:
            call = "（叫了你一声）" if private else "（艾特了你）"
            last_line = f"[{moment}] {prefix}{call}" if private else f"[{moment}] {speaker}：{prefix}{call}"
        content = last_line
        if reserve:
            from .vision import vision_data_url
            url = vision_data_url(quoted_path)
            if url:
                content = [{"type": "text", "text": last_line}, {"type": "image_url", "image_url": {"url": url}}]
            else:
                content = last_line + "\n" + IMAGE_MISSING
        elif quoted_image and vision and not quoted_path:
            content = last_line + "\n" + IMAGE_MISSING
        turns.append({"role": "user", "content": content})
        turns = attach_output_format(turns)
        note = context_note(snapshot.day, speaker=speaker, background=background, world=world or "")
        return checked_reply(self.client.chat(merge_system(system, note), turns, tools), limit)
