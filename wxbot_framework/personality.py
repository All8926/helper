"""对话人格：一段人设正文，只用于聊天。"""
from dataclasses import dataclass, replace
import inspect
from types import MappingProxyType

from .members import SnapshotExpired
from .room_behavior import fill_card_names


@dataclass(frozen=True)
class PersonalityState:
    room: str
    name: str = "默认"
    generation: int = 0


class PersonalityExpired(SnapshotExpired):
    pass


_EXAMPLE = "【对话示例】"
_SAMPLE = "<START>"
_EXAMPLE_KEEP = 2
_EXAMPLE_FALLBACK = 400
# 括号和旁白只在最后一条用户消息上说一次。这里留角色、看图和工具，避免同一段规矩送两遍。
_REPLY_RULES = (
    "assistant 是你已经说过的话，user 是对方的话。"
    "只写这次要发出的回复，不加自己的名字，不替别人说，不把对方的话再说一遍。"
    "表情用 emoji 写进这句话，不要用文字描写自己在发表情。"
    "用户消息里附上的图才算看见，只讲画面，不提路径，也不说这是图片消息。"
    "写成「[图片]」或「[图片：原图不在本机]」的是没看见的图，不要装看见。这次没有图片就不要写「[图片]」。"
    "不调用工具就直接发出，不要说等你查。不需要查就直接回。"
)


def clip_examples(prompt):
    """回复只带前两段对话示例。人设库里的原文不动。没有分段标记时最多留 400 字。"""
    if not isinstance(prompt, str) or _EXAMPLE not in prompt:
        return prompt
    head, tail = prompt.split(_EXAMPLE, 1)
    body = tail.strip()
    samples = [part.strip() for part in body.split(_SAMPLE)[1:] if part.strip()]
    if not samples:
        kept = body[:_EXAMPLE_FALLBACK]
        if kept == body:
            return prompt
    elif len(samples) <= _EXAMPLE_KEEP:
        return prompt
    else:
        kept = "\n".join(f"{_SAMPLE}\n{part}" for part in samples[:_EXAMPLE_KEEP])
    return head.rstrip() + "\n\n" + _EXAMPLE + "\n" + kept


def compose_character(name, prompt):
    """只组装这个人。这次怎么接话由全局提示词决定。"""
    text = prompt.strip() if isinstance(prompt, str) else ""
    body = f"你就是{name}。"
    if text:
        return body + "\n\n" + text
    return body


def _with_rules(task, note):
    """规矩放在会变动的参考背景前面，日期和记忆变了也不用重发前面那段。"""
    parts = [task or "直接回应最后一条用户发言。", _REPLY_RULES]
    if note:
        parts.append(note)
    return "\n\n".join(parts)


def system_with_personality(system, state, prompts=None, *, plain=False, card_system=""):
    """有人格时，角色卡系统提示在最前，人设在后，全局提示词决定这次接谁、查不查、写多长。"""
    raw = system.strip() if isinstance(system, str) else ""
    marker = "【参考背景"
    if marker in raw:
        idx = raw.index(marker)
        task, note = raw[:idx].strip(), raw[idx:].strip()
    else:
        task, note = raw, ""
    if not plain or state.name == "默认":
        return _with_rules(task, note)
    prompt = None if prompts is None else prompts.get(state.name)
    if isinstance(prompt, str):
        prompt = clip_examples(fill_card_names(prompt, state.name))
    if not isinstance(prompt, str):
        return _with_rules(task, note)
    parts = []
    card = card_system.strip() if isinstance(card_system, str) else ""
    if card:
        parts.append(card)
    parts.extend((compose_character(state.name, prompt),
                  f"你是{state.name}。上面决定你知道什么、会怎么想，不是一段要照抄的旁白。",
                  task or "直接回应最后一条用户发言。",
                  _REPLY_RULES))
    if note:
        parts.append(note)
    return "\n\n".join(parts)


def personality_text(text, name):
    """正文按模型原文发送。"""
    return text


def _accepts(func, name):
    """Mock 会吞掉关键字，所以看它真正调用的函数接不接这个参数。"""
    target = getattr(func, "side_effect", None)
    if not callable(target):
        target = func
    try:
        parameters = inspect.signature(target).parameters
    except (TypeError, ValueError):
        return False
    return any(item.kind == inspect.Parameter.VAR_KEYWORD or item.name == name for item in parameters.values())


def _complete(client, system, user, *, image=None, thinking=True):
    """测试替身不一定接收思考开关，只在目标函数声明了该参数时传入。"""
    kwargs = {}
    if image is not None:
        kwargs["image"] = image
    if _accepts(client.complete_json, "thinking"):
        kwargs["thinking"] = thinking
    return client.complete_json(system, user, **kwargs)


class PersonalityLLM:
    def __init__(self, client, state, *, current, prompts=None, guard=None, thinking=True,
                 card_systems=None):
        self.client, self.state, self.current = client, state, current
        # 请求开始时记下人设和角色卡系统提示，避免保存新文案时改写已经发出的请求。
        self.prompts = None if prompts is None else {key: value for key, value in prompts.items()
                                                     if isinstance(value, str)}
        self.card_systems = None if card_systems is None else {
            key: value for key, value in card_systems.items() if isinstance(value, str)}
        self.guard = guard
        self.thinking = thinking is not False

    def complete_json(self, system, user, image=None):
        if not self.current():
            raise PersonalityExpired("人格已切换")
        result = _complete(self.client, system, user, image=image, thinking=self.thinking)
        if not self.current():
            raise PersonalityExpired("人格已切换")
        return result

    def chat(self, system, user, tools=()):
        """纯文本回复。选中人格时不再叠全局提示词。"""
        if not self.current():
            raise PersonalityExpired("人格已切换")
        if isinstance(system, str) and system:
            system = fill_card_names(system, self.state.name)
        card = "" if self.card_systems is None else self.card_systems.get(self.state.name, "")
        card = fill_card_names(card, self.state.name)
        prepared = system_with_personality(system, self.state, self.prompts, plain=True, card_system=card)
        result = self.client.chat(prepared, user, tools, thinking=self.thinking)
        if not self.current():
            raise PersonalityExpired("人格已切换")
        return result


def prepare_switch(message, store):
    """在接收线程中先切换，再分发；下一条艾特无需等待插件确认回复。"""
    if store is None or message.type != 1 or not message.is_group or message.chat_id not in store.groups:
        return message
    if not message.data.get("dispatch_to_plugins", True) or message.data.get("bot_generated"):
        return message
    words = message.text.strip().split(maxsplit=1)
    if not words or words[0] != "/切换人格":
        return message
    data = dict(message.data)
    items = tuple(getattr(store, "personalities", ()) or ())
    names = tuple(item["name"] for item in items if item.get("enabled", True))
    if len(words) != 2 or words[1] not in (*names, "取消"):
        target = words[1] if len(words) == 2 else ""
        if target in {item["name"] for item in items}:
            data["personality_error"] = f"「{target}」已关闭，不能用指令切换。"
        else:
            data["personality_error"] = "用法：/切换人格 " + "|".join((*names, "取消"))
    else:
        name = "默认" if words[1] == "取消" else words[1]
        data["personality_switch"] = store.set_personality(message.chat_id, name)
    return replace(message, data=MappingProxyType(data))


def switch_ack(name, voice=""):
    if name == "默认":
        return "已取消人格，恢复正常回复。"
    if voice:
        return f"已切换：{name}。音色已换成{voice}。"
    return f"已切换：{name}。"


def game_reply(name, accepted, reason, previous, word, following):
    """接龙只报规则结果，不改成某个人的口气。"""
    if accepted:
        return f"接龙成功。{previous} → {word}\n我接：{following}\n请接以“{following[-1]}”开头的成语。"
    return f"接龙失败：{reason}\n下一题仍是：{previous}；请以“{previous[-1]}”开头。"
