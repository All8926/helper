"""收到 /点歌 后搜索网易云，并回复一张可播放的音乐卡片。"""
from __future__ import annotations

import math
import time

from wxbot_framework.sdk import CapabilityError

from .search import SongSearchError, resolve_card

COMMAND = "/点歌"
USAGE = "用法：/点歌 歌名\n例如：/点歌 晴天"


class Plugin:
    def on_load(self, ctx):
        cooldown = ctx.config.get("cooldown_seconds", 8)
        if type(cooldown) not in (int, float) or not math.isfinite(cooldown) or not 0 <= cooldown <= 120:
            raise ValueError("request_song.cooldown_seconds 应为 0 到 120 的有限数值")
        self.cooldown = float(cooldown)
        self.last_request = {}
        self.session_id = None

    def on_unload(self, ctx):
        self.last_request.clear()

    def on_message(self, message, ctx):
        if message.type != 1 or message.is_self or message.data.get("bot_generated"):
            return
        text = message.text.strip()
        if text != COMMAND and not text.startswith(COMMAND + " "):
            return
        query = text[len(COMMAND):].strip()
        if not query:
            ctx.reply(message, USAGE)
            return
        if self.session_id != message.session_id:
            self.last_request.clear()
            self.session_id = message.session_id
        now = time.monotonic()
        previous = self.last_request.get(message.chat_id)
        received = message.received_at
        if type(received) not in (int, float) or not math.isfinite(received) or not 0 <= now - received <= 30:
            return
        if previous is not None and received - previous < self.cooldown:
            return
        self.last_request[message.chat_id] = received
        try:
            card = resolve_card(query)
        except SongSearchError as error:
            ctx.reply(message, str(error))
            return
        self.reply_song(message, ctx, card)

    def reply_song(self, message, ctx, card):
        """搜索完成后发送音乐卡片。发送失败时改回文字说明。"""
        try:
            sent = ctx.reply_music(message, card)
        except (CapabilityError, RuntimeError, ValueError):
            ctx.reply(message, "音乐卡片发送失败，请稍后再试。")
            return False
        if sent is False:
            ctx.reply(message, "音乐卡片发送失败，请稍后再试。")
            return False
        return True
