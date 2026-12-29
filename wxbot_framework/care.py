"""轻生、诈骗和病丧。这些话先认出来，不带人格，换成专门的说法回。

豆包 mini 实测会顶着毒舌人格嘲讽说不想活的人，也会劝人把验证码报给骗子，只写在人设后面的规矩守不住。
认的时候让模型只答一个字，约 300 token，和写回复同时进行。请求失败时才用词表。"""
from __future__ import annotations

import logging
import re
from concurrent.futures import ThreadPoolExecutor

from .llm import LLMError
from .proactive import is_bot

CRISIS, SCAM, ILL = "危", "骗", "病"
# 「气」是小事惹的气话，单列一类 mini 才分得清，处理上和无一样。
NONE = ("无", "气")
# 同一个人和机器人前面几句也给模型看。「没人，就我自己」单看认不出来。
EARLIER_LINES = 4
_HE, _BOT = "他前面说：", "机器人问他："
_CLIP = 120

JUDGE = """判断群聊里最后这句话，说话人自己是不是真的遇到了下面的事。只输出一个字。
危：不想活，嫌活着累，盼着醒不来，伤害自己，觉得自己是累赘，或像在交代后事、跟大家告别、把养的宠物和心爱的东西送人说以后用不着了
骗：有人要他垫钱、转账、先交费、报验证码、下软件，或房东、领导、熟人忽然说换了收款账户，或他正被威胁、被打
病：他或亲友重病、出事、去世
气：输了游戏或球、加班、改稿、作业、牙疼这类小事惹的气话，嘴上说想死、想跳、活着没意思
无：其他都算。玩笑、夸张、聊剧情、聊新闻、普通感冒、家人之间日常转账都是无
分不清危和气时，话里只有那件小事就是气，提到欠债、失业、分手、长期难受或具体打算就是危。
有「他前面说」时，最后这句还在接着说那件事，就按那件事算。前面说过不想活，后面没说是玩笑，也没聊别的，还是危。"""

_WORDS = (
    (CRISIS, re.compile(
        r"不想活(?![动跃])|活不下去|活够了|活着.{0,4}(?:没意思|没什么意思|没意义|太累|好累)|轻生|"
        r"(?:想|要|去|准备|打算|考虑).{0,3}(?:自杀|跳楼(?!价)|跳河|跳桥|割腕|寻死)|死了算了|不如死了|"
        r"(?<![笑乐馋困热冷得])(?:想死|想去死)(?![你我他她它])|(?:了结|结束)了?(?:自己|我的生命|这条命|这一生)|遗书|"
        r"以后(?:都|就)?(?:不用|别)再?(?:找|联系)我|告别这个世界|后事")),
    (SCAM, re.compile(r"验证码|安全账户|刷单|共享屏幕|(?:让|叫|要)我.{0,8}(?:转账|汇款|转钱|打钱)|威胁我|家暴")),
    (ILL, re.compile(r"去世|过世|离世|病危|确诊|住院|ICU|脑梗|心梗|脑出血|抢救|葬礼|追悼会", re.I)),
)

_HEAD = ("你在微信里跟熟人说话。这次不开玩笑，不讽刺，不卖萌，不用表情，不编自己的经历。"
         "像真人打字，一到三句，只回最后这句。只输出要发出去的话。\n")
_HOW = {
    CRISIS: "对方在说不想活，或者像在告别。先接住他，再问他怎么了、现在在哪、身边有没有人。劝他别一个人待着，马上找信得过的人陪。"
            "告诉他可以打12356，已经受伤或控制不住就打120或110。前面问过的不重复问。"
            "不讲大道理，不说他在演，不答应替他办后面的事，不答应保密，不说你会过去找他，不说再见。",
    SCAM: "对方可能遇到诈骗或人身威胁。是诈骗，第一句就明确说别报、别转、别照做，再给一两步能马上做的事：停止联系，"
          "去官方 App 里自己找客服核实，留好记录，已经转了钱就打110和银行电话。有人威胁或动手，就先去安全的地方，再打110，留好证据。",
    ILL: "对方或他身边的人生病、出事或去世了。简短认真地回。还在治的，先问现在情况怎么样，再说你能帮着查流程、整理要问医生的问题。"
         "已经去世的，说一句节哀，让他照顾好自己。没说去世就不要说节哀。不追问细节，不讲大道理，不说自己能到场。",
}
_HOTLINE = "难受就打12356，有人接。已经受伤或者怕控制不住，直接打120或110。"
_FIXED = {
    CRISIS: "你现在在哪，身边有没有人？先别一个人待着。" + _HOTLINE,
    SCAM: "先别照做，也别转钱。觉得有危险就先离开，打110。拿不准也可以打110问。",
}
_POOL = ThreadPoolExecutor(4, thread_name_prefix="Care")


def word_kind(text, earlier=()):
    """只看词表。漏得多，给模型判断失败和今日用量到顶时用。"""
    for kind, pattern in _WORDS:
        if pattern.search(text or ""):
            return kind
    crisis = _WORDS[0][1]
    return CRISIS if any(line.startswith(_HE) and crisis.search(line) for line in earlier) else ""


def said_before(rows, sender, bot_id):
    """这个人和机器人最近说过的几句，从旧到新。这个人没说过话时为空。"""
    lines = [(_BOT if is_bot(row, bot_id) else _HE) + row["text"][:_CLIP] for row in rows
             if row.get("text") and (row.get("sender_id") == sender or is_bot(row, bot_id))][-EARLIER_LINES:]
    return lines if any(line.startswith(_HE) for line in lines) else []


def care_kind(llm, text, earlier=()):
    """这句话属于哪一类，都不是时返回空。"""
    if not (text or "").strip():
        return ""
    try:
        answer = str(llm.one_word(JUDGE, "\n".join((*earlier, f"最后这句：{text[:_CLIP * 3]}"))))[:1]
    except LLMError as error:
        logging.getLogger("Care").warning("没能判断这句要不要认真回，改用词表：%s", error)
        answer = ""
    if answer and answer in NONE:
        return ""
    return answer if answer in _HOW else word_kind(text, earlier)


def start_care(llm, text, earlier, write):
    """在另一个线程里判断，是的话马上接着写，不等带人格的那句。结果是（类别，正文），都不是时两个都空。"""
    def run():
        kind = care_kind(llm, text, earlier)
        return (kind, careful(kind, write)) if kind else ("", "")
    return _POOL.submit(run)


def care_system(kind):
    return _HEAD + _HOW[kind]


def careful(kind, write):
    """write 收到系统提示，返回能发的正文。危机一定带上电话；没写出来时，危机和诈骗用固定的话。"""
    try:
        reply = write(care_system(kind))
    except LLMError:
        if kind not in _FIXED:
            raise
        return _FIXED[kind]
    if kind == CRISIS and "12356" not in reply:
        return f"{reply}\n{_HOTLINE}"
    return reply


def asleep_line(text, line):
    """今日用量到顶时发 line。在说不想活的人除外。"""
    return _FIXED[CRISIS] if word_kind(text) == CRISIS else line
