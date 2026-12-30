"""真正艾特机器人、叫到本群别名，或引用机器人的话时，用本群人格回复。
本群开了未点名回应时，没被点名也可能说话：有人说完并安静几秒，或者到了看群间隔，
先判断现在该不该说，该说才写一句直接发到群里。配了决策模型就由它判断，没配时对话模型在同一次请求里先打分再写。"""
import random
import re
import threading
import time

from wxbot_framework import proactive as pro
from wxbot_framework.chat_tools import chat_tools, oldest_id
from wxbot_framework.decision import Decider
from wxbot_framework.dialogue import (FAILED_LINES, SING_CRITERIA, SING_QUESTION,
                                      VOICE_CONTEXT_LINES, VOICE_CRITERIA, VOICE_QUESTION, checked_reply,
                                      sing_state, singable, transcript_line, voice_state, working_messages)
from wxbot_framework.group_talk import (IDLE_LINES, TOP_SCORE, answer_turns, echoed, group_system, idle_turns, scored_reply,
                                        split_manner)
from wxbot_framework.image_receiver import image_download_pending
from wxbot_framework.llm import LLMError
from wxbot_framework.members import SnapshotExpired
from wxbot_framework.mentions import bot_at_label, names_someone_else, strip_at_labels
from wxbot_framework.memory import (attach_memory_worker, background_text, quote_of, recall_query,
                                    release_memory_worker)
from wxbot_framework.pacing import counting_send, describe_send
from wxbot_framework.personality import PersonalityExpired, related_examples
from wxbot_framework.quoted import reference
from wxbot_framework.room_behavior import is_slash_command
from wxbot_framework.sdk import Message
from wxbot_framework.speech import deliver_model_reply
from wxbot_framework.tts import TTSError
from wxbot_framework.summary import CONTROL
from wxbot_framework.text import group_command
from wxbot_framework.vision import catalog

WATCH_SECONDS = 2
# 只艾特了一声、没带话时，等这么多秒看对方是不是接着说。配置里 bare_call_seconds 可以改，0 表示不等。
BARE_CALL_SECONDS = 3
BARE_CALL_POLL_SECONDS = 0.2
_NOT_WORDS = re.compile(r"[\W_]+")
_TRIGGER = {"hot": "有人刚说完", "beat": "看群"}


class Plugin:
    bare_wait = BARE_CALL_SECONDS

    def on_load(self, ctx):
        self.members = ctx.members
        self.images = catalog
        self._closed = False
        if not self.members.history_enabled:
            raise ValueError("艾特上下文对话需要 history_enabled: true")
        ctx.llm  # 启动时核对配置，不请求接口。
        self.ctx = ctx
        self.bare_wait = _bare_seconds(getattr(ctx, "config", None))
        self.memory = attach_memory_worker(self.members, getattr(ctx, "memory_config_path", None), ctx.logger)
        self.listener = pro.RoomListener()
        self._watch_stop = threading.Event()
        self._watch = threading.Thread(target=self._watch_loop, args=(ctx,), name="UnnamedReplyWatch", daemon=True)
        self._watch.start()

    def on_unload(self, ctx):
        self._closed = True
        release_memory_worker(self.members)
        stop = getattr(self, "_watch_stop", None)
        if stop is not None:
            stop.set()

    def on_message(self, message, ctx):
        if message.type == 3:
            self._remember_image(message)
            return
        room = message.chat_id
        if self.members.addresses_bot(message):
            self.listener.answer_started(room)
            quoted = reference(message)
            native = message.data.get("quoted_message_id") if quoted is not None and quoted.kind == "image" else ""
            if native and not self.images.by_id(native) and image_download_pending(native):
                # 等下载完成的线程不能占住插件队列，否则 ready 进不来。
                threading.Thread(target=self._answer_later, args=(message, ctx, native),
                                 name="QuotedImageReply", daemon=True).start()
                return
            self._answer(message, ctx)
            return
        if self._can_hear(message) and self.members.room_unnamed_reply(room):
            follows = pro.follows_up(self.members.recent_room_lines(room, 600, 8), self.members.account)
            self.listener.heard(room, wait=pro.FOLLOW_QUIET_SECONDS if follows else pro.QUIET_SECONDS)

    def _can_hear(self, message):
        """别人在群里说的普通话。指令和机器人自己的话不算。"""
        text = " ".join(message.text.split())
        return bool(message.type in (1, 49) and message.is_group and message.chat_id in self.members.groups and
                    message.sender_id != self.members.account and not message.data.get("bot_generated") and
                    text and "WXBOT_AT_CHAT_PROBE" not in text and not is_slash_command(text) and
                    not group_command(text) and text.split(maxsplit=1)[0] not in CONTROL)

    def _answer(self, message, ctx):
        """answer_started 之后一定走到这里，结束时登记这条已经处理过。"""
        handled = 0
        try:
            handled = self._answer_once(message, ctx)
        finally:
            self.listener.answer_done(message.chat_id, handled)

    def _answer_once(self, message, ctx):
        """返回这次处理到的消息编号。"""
        if _over_limit(ctx):
            self._reply_asleep(message, ctx)
            return self.members.message_id(message)
        room = message.chat_id
        personality = ctx.personality(message)
        started = time.perf_counter()
        try:
            snapshot = self.members.conversation_snapshot(message)
        except SnapshotExpired:
            ctx.logger.info("艾特对话已取消：这条消息重复送达，或记录已清空")
            return 0
        handled = snapshot.row["id"]
        if self.members.called_again(snapshot.row):
            ctx.logger.info("艾特对话 | 群=%s | 同一个人又叫了一次，和后一句一起回", room)
            return handled
        if self._bare_call(message):
            follow = self._wait_for_more(message, snapshot.row)
            if follow is not None and follow.get("to_bot"):
                ctx.logger.info("艾特对话 | 群=%s | 同一个人又叫了一次，和后一句一起回", room)
                return handled
            if follow is not None and self._completes_call(follow):
                # 先叫一声、再把话说完。回后面这句，前面那声已经在上下文里。
                merged = self._follow_message(message, follow)
                try:
                    snapshot = self.members.conversation_snapshot(merged)
                except SnapshotExpired:
                    ctx.logger.info("艾特对话已取消：这条消息重复送达，或记录已清空")
                    return handled
                message, handled = merged, snapshot.row["id"]
                ctx.logger.info("艾特对话 | 群=%s | 只叫了一声，和接着说的那句一起回", room)
        prepared = time.perf_counter()
        guard = lambda: ctx.response_guard(snapshot, personality)
        try:
            model_seconds, send_seconds, send_detail = self.reply_to_member(message, ctx, snapshot, personality, guard)
            ctx.logger.info("回复耗时 | 群=%s | 人格=%s | 送给模型=%d条 | 窗口=%d条 %.2f秒 | 调用模型 %.2f秒 | 发送 %.2f秒（%s） | 合计 %.2f秒",
                            room, personality.name, len(working_messages(snapshot.messages)), len(snapshot.messages),
                            prepared - started, model_seconds, send_seconds, send_detail, time.perf_counter() - started)
        except SnapshotExpired:
            ctx.logger.info("艾特对话已取消：记录或人格状态已变更")
        except LLMError as error:
            ctx.logger.warning("艾特对话失败：%.2f秒 | %s", time.perf_counter() - started, error)
            try:
                ctx.reply(message, random.choice(FAILED_LINES), delivery_guard=guard)
            except SnapshotExpired:
                pass
        return handled

    def _bare_call(self, message):
        """只叫了机器人一声，后面什么都没说。艾特、名字、标点和表情之外没有别的字。"""
        if message.type != 1 or self.bare_wait <= 0:
            return False
        text = strip_at_labels(message.text)
        for name in sorted(self.members.bot_names(message.chat_id), key=len, reverse=True):
            text = text.replace(name, "")
        return not _NOT_WORDS.sub("", text)

    def _wait_for_more(self, message, row):
        """只叫了一声时等几秒，看这个人是不是接着把话说完。等到就返回那一行，没等到返回 None。

        从收到那声算起。排队已经排过了这几秒就不再等，只看一眼后面有没有。"""
        deadline = message.received_at + self.bare_wait
        while not self._closed:
            found = self.members.next_line_from(row["room"], row["sender_id"], row["id"])
            if found is not None:
                return found
            left = deadline - time.monotonic()
            if left <= 0 or self._watch_stop.wait(min(BARE_CALL_POLL_SECONDS, left)):
                return None
        return None

    def _completes_call(self, row):
        """接着说的这句是不是把刚才那声补完的话。图片、引用、指令和对别人说的话不算。"""
        text = " ".join((row.get("text") or "").split())
        return bool((row.get("kind") or "text") == "text" and not row.get("quote") and text and
                    "WXBOT_AT_CHAT_PROBE" not in text and not is_slash_command(text) and
                    not group_command(text) and text.split(maxsplit=1)[0] not in CONTROL and
                    not names_someone_else(row.get("text") or ""))

    def _follow_message(self, message, row):
        """把流水里接着说的那一行还原成消息，之后的上下文、引用回复都对着它。"""
        data = {key: message.data[key] for key in ("sender_wechat_name",) if message.data.get(key)}
        if row.get("native_id"):
            data["native_message_id"] = row["native_id"]
        return Message(row["text"], message.chat_id, sender_id=row["sender_id"], is_group=True,
                       session_id=row["session_id"], sequence=row["sequence"], data=data)

    def _reply_asleep(self, message, ctx):
        """到了每日上限就不再叫模型，直接回这一句。"""
        from wxbot_framework.token_usage import SLEEP_REPLY
        try:
            snapshot = self.members.conversation_snapshot(message)
            personality = ctx.personality(message)
            guard = lambda: ctx.response_guard(snapshot, personality)
            if not ctx.reply(message, SLEEP_REPLY, delivery_guard=guard):
                ctx.logger.warning("上限提示没有发出 | 群=%s", message.chat_id)
                return
            try:
                self.members.record_bot_reply(message, SLEEP_REPLY)
            except Exception:
                ctx.logger.warning("上限提示已发出，但没有写入群流水")
            ctx.logger.info("今日对话已达上限 | 群=%s", message.chat_id)
        except (SnapshotExpired, PersonalityExpired):
            ctx.logger.info("艾特对话已取消：记录或人格状态已变更")

    def _quotes_picture(self, message):
        quoted = reference(message)
        return quoted is not None and quoted.kind == "image"

    def _quoted_path(self, message):
        """引用图还在本机时返回路径。路径只给程序读文件。"""
        quoted = reference(message)
        native = message.data.get("quoted_message_id") if quoted is not None and quoted.kind == "image" else ""
        return self.images.by_id(native) if native else ""

    def _system(self, personality, background, current, tools=()):
        """人设之外的系统提示：说话规矩、全局提示词、记忆和相近的示例。

        tools 是这次回复带的工具。带了联网搜索时，规矩里关于「查」的说法跟着换。"""
        return group_system(
            self.members.global_prompt,
            background=background,
            examples=related_examples(self.members.personalities, personality.name, current),
            search=any(getattr(tool, "name", "") == "web_search" for tool in tools))

    def _answer_later(self, message, ctx, native):
        """引用图还在下载时，文件一到就回复，最多等 5 秒。"""
        self.images.wait_ready(native, 5)
        if self._closed:
            return
        self._answer(message, ctx)

    def reply_to_member(self, message, ctx, snapshot, personality, delivery_guard):
        """上下文已准备好，在这里生成并发送给群友的回复。返回模型和发送各自的秒数。"""
        started = time.perf_counter()
        room = message.chat_id
        speakers = self._speakers(snapshot.messages)
        speakers[snapshot.speaker_name] = message.sender_id
        tools = chat_tools(ctx.llm, self.members, room, speakers=speakers,
                           before_id=oldest_id(working_messages(snapshot.messages)) or snapshot.row["id"])
        names = self.members.bot_names(room)
        quoted = self._quoted_path(message) if self._quotes_picture(message) else None
        rows = [*snapshot.messages, {**snapshot.row, "speaker": snapshot.speaker_name}]
        # 叫机器人的那个 @名字 不是要找的内容，艾特别人的留着。
        label = bot_at_label(snapshot.current, message.data.get("at_members") or (), self.members.account, names)
        asked = snapshot.current.replace(f"@{label}\u2005", " ") if label else snapshot.current
        background, manner = split_manner(
            self._background(room, [message.sender_id], snapshot.messages, asked, quote_of(snapshot.row)),
            snapshot.speaker_name, names)
        system = self._system(personality, background, snapshot.current, tools)
        turns = answer_turns(snapshot, client=ctx.llm, bot_id=self.members.account, names=names, quoted_image=quoted,
                             manner=manner)
        reply = self._write(ctx.llm_for(message, personality=personality), system, turns, tools, room, rows)
        ctx.logger.info("对话正文 | 群=%s | %s", room, reply)
        model_seconds = time.perf_counter() - started
        if self._sung(message, ctx, reply, delivery_guard):
            self._note_sent(message, ctx, snapshot, reply)
            return model_seconds, time.perf_counter() - started - model_seconds, "清唱"
        speak = self._voice(ctx, room, snapshot.current, reply, snapshot.messages)
        send_seconds, send_detail = self._deliver(message, ctx, snapshot, reply, delivery_guard, speak)
        return model_seconds, send_seconds, send_detail

    def _write(self, llm, system, turns, tools, room, rows):
        """写一句点名回复。模型只照抄了聊天记录，或者没写出能发的话时，再问一次。"""
        for last_try in (False, True):
            raw = llm.chat(system, turns, tools)
            try:
                reply = checked_reply(raw, self.members.reply_limit)
            except LLMError:
                if last_try:
                    raise
                continue
            if not echoed(reply, rows, self.members.account):
                return reply
        raise LLMError("模型只照抄了聊天记录")

    def _remember_image(self, message):
        """下载完成后记下群图片。没点名之前不调用模型。"""
        if (not message.is_group or message.chat_id not in self.members.groups or message.is_self or
                message.data.get("bot_generated") or message.data.get("image_status") != "ready"):
            return
        self.images.remember(message.chat_id, message.sender_id,
                             message.data.get("native_message_id"), message.image_path)

    def _speakers(self, rows):
        """称呼到微信 ID 的对照，给查档案工具用。"""
        return {row["speaker"]: row["sender_id"] for row in rows
                if row.get("speaker") and row.get("sender_id") and not pro.is_bot(row, self.members.account)}

    def _voice(self, ctx, room, heard, reply, rows=()):
        """本群开了自动语音时，问决策模型这句要不要念出来。返回 None 表示按本群语音模式处理。"""
        if not self._auto_voice(room):
            return None
        state = voice_state(heard, reply, rows, self.members.account)
        return Decider(ctx.llm.decision, logger=ctx.logger).yes(
            "voice", VOICE_QUESTION, VOICE_CRITERIA, state,
            threshold=self.members.room_voice_threshold(room))

    def _auto_voice(self, room):
        """本群开了语音、并且设成自动时，才让决策模型决定这句念不念。"""
        speech = getattr(self.ctx, "_speech", None)
        if speech is None or not speech.enabled:
            return False
        state = self.members.voice_selection(room)
        return bool(state.enabled and state.mode == "auto" and state.voice_id)

    def _sung(self, message, ctx, reply, delivery_guard):
        """正文被判成歌词且当前语音会跟唱歌指令时清唱。唱出去返回 True，调用方就不再念或打字。"""
        speech = getattr(ctx, "_speech", None)
        if speech is None or not getattr(speech, "enabled", False) or not speech.can_sing():
            return False
        try:
            selected, voice = speech.selected(message.chat_id)
        except Exception:
            return False
        if voice is None or not selected.enabled:
            return False
        if not Decider(ctx.llm.decision, logger=ctx.logger).yes(
                "sing", SING_QUESTION, SING_CRITERIA, sing_state(reply),
                threshold=self.members.room_sing_threshold(message.chat_id)):
            return False
        if not singable(reply):
            ctx.logger.info("清唱 | 群=%s | 正文不适合直接清唱，改回普通回复", message.chat_id)
            return False
        try:
            if speech.sing(ctx, message, reply, delivery_guard=delivery_guard):
                ctx.logger.info("清唱 | 群=%s | 已发送", message.chat_id)
                return True
        except (TTSError, RuntimeError, SnapshotExpired) as error:
            ctx.logger.warning("清唱没有发出，改回普通回复：%s", error)
        return False

    def _note_sent(self, message, ctx, snapshot, reply):
        try:
            self.members.record_bot_reply(message, reply, reply_to=snapshot.row["id"])
        except Exception:
            ctx.logger.warning("机器人回复已发出，但没有写入群流水")
        try:
            self._remember(message, snapshot, reply)
        except Exception:
            ctx.logger.warning("回复已发出，个人档案没有排队")

    def _deliver(self, message, ctx, snapshot, reply, delivery_guard, speak=None):
        display = self.members.display_name(message.sender_id, message.chat_id) or snapshot.speaker_name
        started = time.perf_counter()
        with counting_send() as clock:
            deliver_model_reply(ctx, message, reply, display_name=display, delivery_guard=delivery_guard, speak=speak)
        send_seconds = time.perf_counter() - started
        send_detail = describe_send(clock, send_seconds)
        self._note_sent(message, ctx, snapshot, reply)
        return send_seconds, send_detail

    def _remember(self, message, snapshot, reply):
        """回复发出后才排队整理，不占用这次回复的等待。"""
        worker = getattr(self, "memory", None)
        if worker is not None:
            worker.schedule(message.chat_id)

    def _background(self, room, speaker_ids, rows, current, quote=""):
        """带上长期记忆。按当前这句和它引用的话去找，再补最近几句上文。"""
        query = recall_query(current, [*(row.get("text") or "" for row in rows), quote])
        return background_text(self.members, room, speaker_ids, query, getattr(self.memory, "config_path", None))

    def _watch_loop(self, ctx):
        """定时检查各群：有人说完就等安静再判断，平时也按看群间隔看一眼。"""
        while not self._watch_stop.wait(WATCH_SECONDS):
            try:
                self._watch_once(ctx, background=True)
            except RuntimeError:
                return
            except Exception:
                ctx.logger.exception("未点名回应巡检出错")

    def _speak_in_background(self, ctx, room, trigger, last, direct):
        """各群的插话各写各的，一个群在等模型时不耽误看别的群。同一个群同时只写一句。"""
        if not self.listener.speak_started(room):
            return

        def run():
            try:
                self._speak_up(ctx, room, trigger, last, direct=direct)
            except RuntimeError:
                # 成员库已经关闭，机器人在退出。
                pass
            except Exception:
                ctx.logger.exception("未点名回应出错")
            finally:
                self.listener.speak_done(room)

        try:
            threading.Thread(target=run, name="UnnamedReply", daemon=True).start()
        except RuntimeError:
            # 线程起不来时就在巡检线程里写，和原来一样。
            run()

    def _watch_once(self, ctx=None, now=None, *, background=False):
        """看一遍各群。background 为真时，要说的话放到后台线程去写，这里接着看下一个群。"""
        ctx = ctx or getattr(self, "ctx", None)
        if ctx is None:
            return
        bot = self.members.account
        for room in list(self.members.groups):
            if self._watch_stop.is_set():
                return
            if "mention_chat" in self.members.disabled_plugins(room) or not self.members.room_unnamed_reply(room):
                continue
            minutes = self.members.room_glance_minutes(room)
            lines = self.members.recent_room_lines(room, max(minutes, 10) * 60, 12)
            while lines and pro.is_bot(lines[-1], bot):
                lines.pop()
            last = lines[-1] if lines else None
            age = last.get("age_seconds") if last else None
            quiet = isinstance(age, (int, float)) and age >= pro.QUIET_SECONDS
            direct = self._talking_to_bot(room, lines)
            trigger = self.listener.take(room, minutes=minutes, limit=self.members.room_hourly_limit(room),
                                         last_id=last["id"] if last else None, quiet=quiet, direct=direct, now=now)
            if trigger and last is not None and pro.worth_asking(lines, bot):
                if background:
                    self._speak_in_background(ctx, room, trigger, last, direct)
                else:
                    self._speak_up(ctx, room, trigger, last, direct=direct, now=now)

    def _talking_to_bot(self, room, lines):
        """没有艾特，但这句是接着跟机器人说的，或者提到了它的名字。"""
        if not lines:
            return False
        text = lines[-1].get("text") or ""
        return pro.follows_up(lines, self.members.account) or any(name in text for name in self.members.bot_names(room))

    def _wants_to_speak(self, ctx, room, label, chosen, last):
        """配了决策模型时由它判断。没配或调用失败时返回 None，交给对话模型自己打分。"""
        transcript = [{**transcript_line(row, current=row is last), "bot": pro.is_bot(row, self.members.account)}
                      for row in chosen]
        state = {"trigger": label, "transcript": transcript[-20:], "names": list(self.members.bot_names(room))}
        return Decider(ctx.llm.decision, logger=ctx.logger).verdict(
            "speak", pro.SPEAK_QUESTION, (), state,
            threshold=self.members.room_speak_threshold(room), scale=pro.SPEAK_LEVELS)

    def _speak_up(self, ctx, room, trigger, last, *, direct=False, now=None):
        """该说才写一句，直接发到群里。生成期间有人点名就作废，让点名回复去接。"""
        if _over_limit(ctx):
            ctx.logger.info("未点名回应 | 群=%s | 今日对话已达上限，不触发", room)
            return
        started = time.perf_counter()
        label = _TRIGGER.get(trigger, trigger)
        calls = self.listener.calls(room)
        hours, _ = self.members.context_window(room)
        chosen = working_messages(self.members.recent_room_lines(room, hours * 3600, 80))
        cutoff = next((index for index, row in enumerate(chosen) if row["id"] == last["id"]), None)
        if cutoff is None:
            return
        chosen = chosen[:cutoff + 1]
        last = chosen[-1]
        wanted = self._wants_to_speak(ctx, room, label, chosen, last)
        if wanted is None:
            if ctx.llm.decision["fallback"]["speak"] <= 0:
                wanted = False
            elif not direct and not self.listener.may_judge(
                    room, self.members.room_hourly_limit(room) * pro.JUDGE_PER_LINE, now=now):
                ctx.logger.info("未点名回应 | 群=%s | 这一小时判断次数已用完", room)
                return
        if wanted is False:
            ctx.logger.info("未点名回应 | 群=%s | 触发=%s | 不说 | %.2f秒", room, label, time.perf_counter() - started)
            return
        anchor = self._anchor(room, last)
        bot = self.members.account
        try:
            personality = ctx.personality(anchor)
            names = self.members.bot_names(room)
            text = last.get("text") or ""
            # 只是看看要不要接时，不做向量检索。
            recall = direct or wanted is True
            background = self._background(room, self._speaker_ids(chosen), chosen if recall else (), text if recall else "")
            tools = chat_tools(ctx.llm, self.members, room, speakers=self._speakers(chosen),
                               before_id=oldest_id(chosen[-IDLE_LINES:])) if direct or wanted else ()
            system = self._system(personality, background, text, tools)
            turns = idle_turns(chosen, client=ctx.llm, bot_id=bot, names=names, scored=wanted is None)
            reply = ctx.llm_for(anchor, personality=personality).chat(system, turns, tools)
            if wanted is None:
                score, reply = scored_reply(reply)
                threshold = self.members.room_speak_threshold(room)
                if score / TOP_SCORE < threshold:
                    ctx.logger.info("未点名回应 | 群=%s | 触发=%s | 想接的程度 %d/3，门槛 %.2f | 不说 | %.2f秒",
                                    room, label, score, threshold, time.perf_counter() - started)
                    return
            reply = checked_reply(reply, self.members.reply_limit)
            if echoed(reply, chosen, bot):
                raise LLMError("模型只照抄了聊天记录")
            ctx.logger.info("对话正文 | 群=%s | %s", room, reply)
        except (LLMError, PersonalityExpired) as error:
            ctx.logger.warning("未点名回应失败：%.2f秒 | %s", time.perf_counter() - started, error)
            self.listener.note_failed(room, now=now)
            return
        if self.listener.calls(room) != calls:
            ctx.logger.info("未点名回应 | 群=%s | 有人点名，这句不发了", room)
            return
        voice_rows = self.members.recent_room_lines(room, hours * 3600, VOICE_CONTEXT_LINES, clip=None)
        guard = lambda: ctx.personality_guard(personality)
        try:
            if not self._sung(anchor, ctx, reply, guard):
                speak = self._voice(ctx, room, last.get("text"), reply, voice_rows)
                deliver_model_reply(ctx, anchor, reply, delivery_guard=guard, speak=speak)
        except SnapshotExpired:
            ctx.logger.info("未点名回应已取消：人格已切换")
            self.listener.note_failed(room, now=now)
            return
        except RuntimeError as error:
            ctx.logger.warning("未点名回应没有发出 | 群=%s | %s", room, error)
            self.listener.note_failed(room, now=now)
            return
        if not direct:
            self.listener.bot_spoke(room, now=now)
        try:
            self.members.record_bot_reply(anchor, reply, reply_to=last["id"])
        except Exception:
            ctx.logger.warning("未点名回应已发出，但没有写入群流水")
        ctx.logger.info("未点名回应 | 群=%s | 触发=%s | 已发送 | %.2f秒", room, label, time.perf_counter() - started)
        worker = getattr(self, "memory", None)
        if worker is not None:
            worker.schedule(room)

    def _speaker_ids(self, rows):
        """窗口里最近说话的几位群友。他们的核心印象每轮都带。"""
        speakers = []
        for row in reversed(rows):
            sender = row.get("sender_id")
            if not sender or pro.is_bot(row, self.members.account) or sender in speakers:
                continue
            speakers.append(sender)
            if len(speakers) >= 4:
                break
        return speakers

    def _anchor(self, room, last):
        return Message("", room, sender_id=self.members.account, is_group=True,
                       session_id=last.get("session_id") or "", sequence=0)


def _bare_seconds(options):
    """配置里的 bare_call_seconds，0–10 秒。没写或写错时用默认值。"""
    try:
        value = options.get("bare_call_seconds", BARE_CALL_SECONDS)
    except AttributeError:
        return BARE_CALL_SECONDS
    if type(value) not in (int, float) or not 0 <= value <= 10:
        return BARE_CALL_SECONDS
    return value


def _over_limit(ctx):
    from wxbot_framework.token_usage import dialogue_blocked
    try:
        return dialogue_blocked(ctx.llm)
    except Exception:
        return False
