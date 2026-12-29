"""群聊怎么说话：聊天记录怎么写给模型、这次轮到接谁、模型的话怎么变成要发的几条消息。"""
from __future__ import annotations

import re
from datetime import datetime

from .dialogue import (CARE_RULES, IMAGE_MARK, IMAGE_MISSING, checked_reply, context_note, image_ids, is_bot_row, merge_system,
                       nudges, picture_part, sees_images, transcript_text, usable_image_path, working_messages)
from .members import BEIJING
from .mentions import readable_at, strip_at_labels

GAP_SECONDS = 20 * 60
IDLE_LINES = 14
MAX_BUBBLES = 3
BUBBLE_CHARS = 60
_WEEKDAYS = "一二三四五六日"

GROUP_RULES = """【群里怎么说话】
下面给你的是微信群聊天记录，一行一条。「你」是你自己说过的话，「你 → 甲」是你在回甲。「@你」是在叫你，「@乙」是在跟乙说话，不是说你。（引用丙「…」）是在接丙的那句。谁说的、冲谁说的，照记录来，别安错人。
你就是群里的一个人，拿手机随手打字：
- 只接轮到你的那一句。别人问的、你已经答过的，都不再提。
- 短。闲聊几个字到二十来个字，对方真要办法才写长。
- 抓住这句话里具体的那个点来接，有自己的态度，能逗就逗。不复述，不总结，不讲道理，别老用反问收尾。
- 换着说。上面你用过的开头、句式和梗，这次不用。别每句都带「～」「哈哈」和表情。
- 想好再写，不在消息里改口重说。
- 不知道就说不知道，不编经历和数据，也别说「刚查了」「我查一下」。
- 多数时候发一条。想连着发就换行，一行一条，最多三条。
- 附上的图直接聊画面。写成「[图片]」的是没给你看的图，别装看见。
- 只输出要发出去的话，不带名字、时间、括号动作和旁白。
""" + CARE_RULES

SCORE_RULE = """没人点名叫你。先看最后这句，给自己想不想接打个分：
0 是哈哈、收到、表情，或者别人两个人之间的事。
1 是他们自己聊得下去，你插进去多余。
2 是有问句没人答、有槽点、有笑话空着，在场的人会顺嘴接一句。
3 是在问你、叫你、接着跟你聊、反驳你。
第一行只写这个数字。0 和 1 到此为止，后面什么都不写。2 和 3 就换行，写你要发的话。"""
TOP_SCORE = 3


def group_system(global_prompt="", *, background="", world="", examples=""):
    """规矩和全局提示词每轮一样，放在会变的背景前面。时间写在最后一条用户消息里。"""
    return merge_system(GROUP_RULES, global_prompt, context_note(background=background, world=world, examples=examples))


def split_manner(background, name, names=()):
    """把「这个人平时怎么跟机器人说话」从记忆里拿出来，好放到最后。返回（剩下的记忆，相处方式）。

    埋在系统提示中段时，mini 对谁都一个样。"""
    kept, manner = [], []
    for line in (background or "").split("\n"):
        about = line.startswith(f"- {name}：") and any(word in line for word in ("机器人", *names))
        (manner if about else kept).append(line)
    text = "；".join(re.sub(r"^(?:档案|约定|偏好)：", "", line.split("：", 1)[1]).strip("。") for line in manner)
    rest = "\n".join(kept)
    return re.sub(r"核心印象：\n?(?=$|与这句相关的记忆：)", "", rest).strip(), text


def _moment(row):
    try:
        return datetime.fromisoformat(str(row.get("received_at"))).astimezone(BEIJING)
    except (TypeError, ValueError):
        return None


def _gap(before, after):
    if before is None or after is None:
        return ""
    seconds = (after - before).total_seconds()
    if seconds < GAP_SECONDS:
        return ""
    return f"（隔了{round(seconds / 60)}分钟）" if seconds < 5400 else f"（隔了{round(seconds / 3600)}小时）"


def who_says(row, bot_id):
    if is_bot_row(row, bot_id):
        return f"你 → {row['reply_name']}" if row.get("reply_name") else "你"
    speaker = row.get("speaker") or "群友"
    return f"{speaker}（引用{row['quote']}）" if row.get("quote") else speaker


def chat_line(row, bot_id=""):
    """一条消息写成一行。空艾特只留 @你。"""
    text = transcript_text(readable_at(row.get("text") or "", row.get("bot_label") or ""))
    return f"{who_says(row, bot_id)}：{text}" if text else ""


def _transcript(rows, bot_id, shown, vision):
    """返回文字和图片交替的片段。"""
    parts, before = [], None
    for row in rows:
        now = _moment(row)
        gap = _gap(before, now)
        before = now or before
        if gap:
            parts.append(gap)
        if row.get("kind") != "image":
            line = chat_line(row, bot_id)
            if line:
                parts.append(line)
            continue
        label = who_says(row, bot_id)
        picture = picture_part(usable_image_path(row)) if id(row) in shown else None
        if picture:
            parts.extend((f"{label}：{IMAGE_MARK}，图在下面", picture))
        else:
            parts.append(f"{label}：{IMAGE_MISSING if id(row) in shown or vision and not usable_image_path(row) else IMAGE_MARK}")
    return parts


def _content(parts):
    """相邻文字合成一段。没有图片时就是一个字符串。"""
    merged = []
    for part in parts:
        if isinstance(part, str) and merged and isinstance(merged[-1], str):
            merged[-1] += "\n" + part
        else:
            merged.append(part)
    if len(merged) == 1:
        return merged[0]
    return [{"type": "text", "text": part} if isinstance(part, str) else part for part in merged]


def _clock(now):
    return f"现在是{now:%m月%d日} 周{_WEEKDAYS[now.weekday()]} {now:%H:%M}。"


def _called(names):
    return f"群里的人叫你{'、'.join(names)}。" if names else ""


def _unanswered(rows, sender, bot_id):
    """这个人在机器人上次开口之后，还有没被回的点名。"""
    for row in reversed(rows):
        if is_bot_row(row, bot_id):
            return False
        if row.get("to_bot") and row.get("sender_id") == sender:
            return True
    return False


def answer_turns(snapshot, *, client, bot_id="", names=(), quoted_image=None, now=None, manner="", plain=False):
    """有人点名时发给模型的内容。最后一行就是要接的那句。

    quoted_image 为 None 表示没引用图片，为空字符串表示引用了但原图不在本机。
    manner 是这个人平时怎么跟机器人说话。plain 为真时只写记录，不带相处方式和提醒。"""
    vision = sees_images(client)
    rows = working_messages(snapshot.messages)
    quoted = usable_image_path({"image_path": quoted_image}) if quoted_image else ""
    repeated = bool(quoted and any(usable_image_path(row) == quoted for row in rows))
    alone = quoted if vision and quoted and not repeated else ""
    shown = image_ids(rows, reserve=1 if alone else 0, skip_paths=(alone,) if alone else (), bot_id=bot_id,
                      force_paths=(quoted,) if repeated else ()) if vision else set()
    current = {**snapshot.row, "speaker": snapshot.speaker_name}
    parts = _transcript(rows, bot_id, shown, vision)
    parts.append(chat_line(current, bot_id) or f"{who_says(current, bot_id)}：@你")
    if quoted_image is not None and vision and not repeated:
        picture = picture_part(alone) if alone else None
        parts.extend(("引用的图在下面", picture) if picture else (IMAGE_MISSING,))
    name = snapshot.speaker_name or "群友"
    task = f"轮到你说。{name}在跟你说话，接最后这句。"
    if _unanswered(rows, current.get("sender_id"), bot_id):
        task += f"{name}前面叫你的那句也还没回，合在一起回。"
    if not plain:
        if manner:
            task += f"你记得的{name}：{manner}。照你们平时的样子跟他说。"
        task += nudges(current.get("text"))
    parts.append(f"\n【{_clock(now or datetime.now(BEIJING))}{_called(names)}{task}只发要说的话。】")
    return [{"role": "user", "content": _content(parts)}]


def idle_turns(rows, *, client, bot_id="", names=(), scored=False, now=None):
    """没人点名时发给模型的内容。scored 为真时让模型先给自己打分。"""
    vision = sees_images(client)
    rows = working_messages(rows)[-IDLE_LINES:]
    shown = image_ids(rows, bot_id=bot_id) if vision else set()
    parts = _transcript(rows, bot_id, shown, vision)
    task = SCORE_RULE if scored else "没人点名叫你，你自己想接最后这句，直接对群里说。"
    parts.append(f"\n【{_clock(now or datetime.now(BEIJING))}{_called(names)}{task}】")
    return [{"role": "user", "content": _content(parts)}]


_SCORED = re.compile(r"^\s*([0-3])\s*分?\s*(?:$|[\n:：|，,。.])\s*(.*)$", re.S)


def scored_reply(text):
    """拆开分数和要说的话。模型忘了写分数、直接说了话，就当它想接。"""
    found = _SCORED.match(str(text or ""))
    if found is None:
        return TOP_SCORE, str(text or "").strip()
    line = found[2].strip()
    return (int(found[1]) if line else 0), line


def spoken(text, names=()):
    """去掉模型照着记录抄出来的时间、名字、引用和图片占位。names 是机器人和记录里各人的称呼。"""
    labels = "|".join(re.escape(name) for name in ("你", *names) if name)
    prefix = re.compile(rf"^(?:\[\d{{1,2}}:\d{{2}}\]\s*)?(?:(?:{labels})(?:\s*→\s*[^：:\n]{{1,64}})?(?:（引用[^\n]*?」）)?[：:]\s*)?(?:（引用[^\n]*?」）[：:]?\s*)?(?:@(?:{labels})\s+)*(?:#+\s+)?")
    lines = (prefix.sub("", line.strip(), count=1) for line in str(text or "").splitlines())
    return "\n".join(line for line in lines if line and line not in (IMAGE_MARK, IMAGE_MISSING)
                     and not re.fullmatch(r"[（(][^）)]*[）)]", line))


def _bare(text):
    return "".join(ch for ch in strip_at_labels(str(text or "")) if ch.isalnum())


def echoed(text, rows, bot_id=""):
    """有一行和别人说过的某句一字不差，是模型在复读。「在」「哈哈」这种短句不算。"""
    said = {_bare(row.get("text")) for row in rows if not is_bot_row(row, bot_id)}
    return any(len(line) >= 4 and line in said for line in map(_bare, str(text or "").splitlines()))


def finished(text, limit, names=()):
    """模型写的话变成能发的正文。没剩下可发的内容时抛 LLMError。"""
    return checked_reply(spoken(checked_reply(text, limit), names), limit)


def stage_direction(text):
    """整句都在括号里，是模型在解释自己为什么不说话。"""
    return bool(re.fullmatch(r"\s*[（(\[【][^）)\]】]*[）)\]】]\s*", str(text or "")))


def bubbles(text):
    """短句换行就分几条发，像人连着打字。步骤、清单、代码和长段落保持一整条。"""
    lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    listed = any(re.match(r"(?:[-*•#>]|```|\d+[.、)）])", line) for line in lines)
    if not 1 < len(lines) <= MAX_BUBBLES or listed or any(len(line) > BUBBLE_CHARS for line in lines):
        return [text]
    return lines
