"""对话人格：一段人设正文，只用于聊天。"""
from dataclasses import dataclass, replace
import inspect
from types import MappingProxyType

from .members import SnapshotExpired
from .room_behavior import fill_card_names, persona_item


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
_RELATED_KEEP = 2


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


def _grams(text):
    kept = "".join(ch for ch in text.casefold() if ch.isalnum())
    return {kept[index:index + 2] for index in range(len(kept) - 1)}


def related_examples(personalities, name, text, limit=_RELATED_KEEP):
    """每轮固定带的两段之外，再挑几段和这句话最像的对话示例。没有像的就不带。"""
    prompt = persona_item(personalities, name).get("prompt") or ""
    wanted = _grams(text or "")
    if _EXAMPLE not in prompt or not wanted:
        return ""
    samples = [part.strip() for part in prompt.split(_EXAMPLE, 1)[1].split(_SAMPLE)[1:] if part.strip()]
    scored = []
    for order, sample in enumerate(samples[_EXAMPLE_KEEP:]):
        heard = _grams(sample.splitlines()[0].split("：", 1)[-1].split(":", 1)[-1])
        shared = len(heard & wanted)
        if shared:
            scored.append((-shared / (len(heard) + len(wanted)), order, sample))
    return "\n".join(fill_card_names(sample, name) for _, _, sample in sorted(scored)[:limit])


def system_with_personality(system, state, prompts=None, *, plain=False, card_system=""):
    """有人格时，角色卡系统提示在最前，人设在后。system 是这次的说话规矩和参考背景。

    人格名只是给人选的标签，不写给模型，否则选了「通用」它会以为自己叫通用。
    人设和规矩每轮不变，放在会变的背景前面，服务商的前缀缓存才能命中。"""
    text = system.strip() if isinstance(system, str) else ""
    prompt = prompts.get(state.name) if plain and state.name != "默认" and prompts is not None else None
    if not isinstance(prompt, str):
        return text
    prompt = clip_examples(fill_card_names(prompt, state.name))
    card = card_system.strip() if isinstance(card_system, str) else ""
    note = "对话示例只学口气，里面的句子和事不要照搬。" if _EXAMPLE in prompt else ""
    return "\n\n".join(part for part in (card, prompt.strip(), note, text) if part)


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
        """纯文本回复。选中人格时把人设放在最前面。"""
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
