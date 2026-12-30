"""未点名回应：没人点名时，机器人按自己有多想接话来判断。活跃度不进这道题。

有人说完，等群里安静几秒再判断。平时也按看群间隔看一眼。
两种时机说出去的话，都算进本群每小时上限。点名回复，以及刚聊过的人接着跟机器人说的那句，不算。"""
from __future__ import annotations

import threading
import time

from .mentions import names_someone_else

QUIET_SECONDS = 6
# 刚跟机器人聊过的人接着说，不用等那么久。
FOLLOW_QUIET_SECONDS = 3
FOLLOW_GAP = 180
HOUR = 3600
RETRY_SECONDS = 180
# 没有决策模型时，每说一句最多让对话模型判断这么多次，避免热闹的群一直耗 token。
JUDGE_PER_LINE = 4

SPEAK_QUESTION = "你已经是这个群里的一员。看着标成 current 的最新一条人话。names 是别人对你的叫法，bot 为 true 的是你自己说过的话。你现在有多想接这一句？"
SPEAK_LEVELS = (
    "我不接。这句是嗯、哈哈、表情或斗图，是两个人的私事，或者我刚说过、还没有新的人话。",
    "我只是在旁边。群里自己聊得下去，这句不是跟我说的，我也不在这段对话里。不说话很正常。",
    "我自然会接。我已经在这段对话里，或者有个问句、槽点、笑话还空着，接一句就像在场的人。",
    "我不回反而不自然。这句叫了我的名字，或者是在回复、追问、反驳我刚说的话。",
)


def is_bot(row, bot_id):
    return bool(row.get("bot") or (bot_id and row.get("sender_id") == bot_id))


def _to_someone_else(row):
    """这句是艾特别人，或者引用了别人的话。"""
    quote = row.get("quote") or ""
    return bool(names_someone_else(row.get("text") or "", row.get("bot_label") or "") or
                quote and not quote.startswith("你「"))


def _gap(earlier, later):
    first, second = earlier.get("age_seconds"), later.get("age_seconds")
    return first - second if first is not None and second is not None else 0


def follows_up(rows, bot_id):
    """机器人刚回完一个人，这个人没转头找别人，接着又说了一句。"""
    if not rows or is_bot(rows[-1], bot_id) or _to_someone_else(rows[-1]):
        return False
    last, others = rows[-1], 0
    for row in reversed(rows[:-1]):
        if is_bot(row, bot_id):
            return row.get("reply_sender") == last["sender_id"] and _gap(row, last) <= FOLLOW_GAP
        others += row["sender_id"] != last["sender_id"]
        if others > 2:
            return False
    return False


def _just_the_two(humans):
    """从最后一句往前，只有两个人在说，而且其中有人点了对方的名。"""
    people, aimed = set(), False
    for index in range(len(humans) - 1, -1, -1):
        row = humans[index]
        if len(people | {row["sender_id"]}) > 2 or _gap(row, humans[-1]) > FOLLOW_GAP:
            break
        people.add(row["sender_id"])
        aimed = aimed or _to_someone_else(row)
    return aimed and len(people) == 2


def worth_asking(rows, bot_id):
    """不用问模型就知道不该接的，在这里挡掉：跟别人说的话、两个人的私聊。"""
    humans = [row for row in rows if not is_bot(row, bot_id)]
    if not humans:
        return False
    last = humans[-1]
    if last.get("kind") == "image":
        return True
    text = " ".join((last.get("text") or "").split())
    if not text or _to_someone_else(last):
        return False
    return not _just_the_two(humans)


class RoomListener:
    """每个群一份状态，艾特回复和未点名回应靠它错开，同一句话只会被接一次。

    seen 是已经处理过的最后一条人类发言，busy 是正在生成的点名回复数，calls 是被点名的次数，
    speaking 表示这个群有一句插话正在后台写。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._rooms = {}

    def _state(self, room):
        return self._rooms.setdefault(room, {"seen": None, "glanced": None, "beats": [], "judged": [],
                                             "due": None, "retry_after": None, "busy": 0, "calls": 0,
                                             "speaking": False})

    def speak_started(self, room):
        """这个群开始在后台写一句插话。已经有一句在写时返回 False。"""
        with self._lock:
            state = self._state(room)
            if state["speaking"]:
                return False
            state["speaking"] = True
            return True

    def speak_done(self, room):
        with self._lock:
            self._state(room)["speaking"] = False

    def bot_spoke(self, room, now=None):
        """机器人主动说了一句，算进每小时上限。"""
        with self._lock:
            self._state(room)["beats"].append(time.monotonic() if now is None else now)

    def answer_started(self, room):
        """有人点名，交给点名回复。没判断的那次作废，正在写的插话也不再发。"""
        with self._lock:
            state = self._state(room)
            state["due"] = None
            state["busy"] += 1
            state["calls"] += 1

    def answer_done(self, room, message_id=0):
        """点名回复结束，这条和更早的发言都算处理过。"""
        with self._lock:
            state = self._state(room)
            state["busy"] = max(0, state["busy"] - 1)
            state["seen"] = max(state["seen"] or 0, message_id or 0) or None

    def calls(self, room):
        with self._lock:
            return self._state(room)["calls"]

    def note_failed(self, room, now=None):
        """这次没发出去。歇一会儿再判断，避免连续搜索却不说话。"""
        moment = time.monotonic() if now is None else now
        with self._lock:
            state = self._state(room)
            state["retry_after"] = moment + RETRY_SECONDS
            state["due"] = None

    def heard(self, room, now=None, *, wait=QUIET_SECONDS):
        """群里有人说了一句。等安静几秒再判断要不要接，不限机器人是不是刚说过话。"""
        moment = time.monotonic() if now is None else now
        with self._lock:
            self._state(room)["due"] = moment + wait

    def may_judge(self, room, limit, now=None):
        """这一小时还能不能再让对话模型判断一次。能就记一次。"""
        moment = time.monotonic() if now is None else now
        with self._lock:
            state = self._state(room)
            state["judged"] = [item for item in state["judged"] if moment - item < HOUR]
            if len(state["judged"]) >= limit:
                return False
            state["judged"].append(moment)
            return True

    def take(self, room, *, minutes, limit, last_id, quiet, direct=False, now=None):
        """该判断时返回 "hot" 或 "beat"，否则返回 None。

        last_id 是最近一条人类发言的编号，quiet 表示它已经过了防抖时间。
        direct 表示这句是接着跟机器人说的，不受每小时上限限制。"""
        moment = time.monotonic() if now is None else now
        with self._lock:
            state = self._state(room)
            state["beats"] = [item for item in state["beats"] if moment - item < HOUR]
            if state["busy"] or (state["retry_after"] is not None and moment < state["retry_after"]):
                return None
            if state["speaking"]:
                # 上一句插话还在写。这期间有人说话留下的 due 不动，写完后再判断。
                return None
            fresh = last_id is not None and last_id > (state["seen"] or 0)
            allowed = limit > 0 and (direct or len(state["beats"]) < limit)
            if state["due"] is not None:
                if moment < state["due"]:
                    return None
                state["due"] = None
                if fresh:
                    state["seen"] = last_id
                # 安静后再接。这一小时主动说过的话已经到上限时，这次也不接。
                return "hot" if fresh and allowed else None
            if minutes <= 0 or not allowed:
                return None
            if state["glanced"] is None:
                # 刚启动时先记下时间，满一个间隔再看，避免把重启前的聊天当成新发言。
                state["glanced"] = moment
                state["seen"] = max(state["seen"] or 0, last_id or 0) or None
                return None
            if moment - state["glanced"] < minutes * 60 or not fresh or not quiet:
                return None
            state["glanced"], state["seen"] = moment, last_id
            return "beat"
