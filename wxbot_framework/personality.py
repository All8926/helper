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


def compose_character(name, prompt):
    """只组装这个人。这次怎么接话由全局提示词决定。"""
    text = prompt.strip() if isinstance(prompt, str) else ""
    body = f"你就是{name}。"
    if text:
        return body + "\n\n" + text
    return body


def system_with_personality(system, state, prompts=None, *, plain=False, card_system=""):
    """有人格时，角色卡系统提示在最前，人设在后，全局提示词决定这次接谁、查不查、写多长。"""
    raw = system.strip() if isinstance(system, str) else ""
    marker = "【参考背景"
    if marker in raw:
        idx = raw.index(marker)
        task, note = raw[:idx].strip(), raw[idx:].strip()
    else:
        task, note = raw, ""
    tool_rule = (
        "你在微信里直接回话：assistant 消息是你之前亲口说过的原话，user 消息是群友或对方的发言。"
        "你只输出这次要发出去的回复正文，不加自己的名字前缀、不替别人发言、也不原样复读对方的话。"
        "想带表情时把 emoji 直接写进这句话。不要用文字描写自己发了什么表情。\n"
        "能看见的图片已经附在对应用户消息里。回复只讲画面里的内容，不要提文件路径，也不要说明这是一条图片消息。"
        "写成「[图片]」或「[图片：原图不在本机]」的，是你没看见的图，不要装看见。这次没有图片时，不要自己写「[图片]」。"
        "一旦不调工具直接输出文字，本轮就会立刻发出并结束，所以不要用文字说“等我查一下”。"
        "不需要查资料时直接回复。\n"
        "这条会直接发到微信。只写你要发出的那句话，不要写括号、动作、神态、心理或旁白，也不要交代你怎么改写的。"
        "角色系统提示里明确允许的旁白才可以写。"
    )
    if not plain or state.name == "默认":
        parts = [task or "直接回应最后一条用户发言。"]
        if note:
            parts.append(note)
        parts.append(tool_rule)
        return "\n\n".join(parts)
    prompt = None if prompts is None else prompts.get(state.name)
    if isinstance(prompt, str):
        prompt = fill_card_names(prompt, state.name)
    if not isinstance(prompt, str):
        parts = [task or "直接回应最后一条用户发言。"]
        if note:
            parts.append(note)
        parts.append(tool_rule)
        return "\n\n".join(parts)
    parts = []
    card = card_system.strip() if isinstance(card_system, str) else ""
    if card:
        parts.append(card)
    parts.extend((compose_character(state.name, prompt),
                  f"你是{state.name}。上面决定你知道什么、会怎么想，不是一段要照抄的旁白。",
                  task or "直接回应最后一条用户发言。"))
    if note:
        parts.append(note)
    parts.append(tool_rule)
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
