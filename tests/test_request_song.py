"""点歌指令、搜歌结果和音乐卡片发送。不连接微信或外网。"""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from plugins.request_song import COMMAND, USAGE, Plugin
from plugins.request_song.search import SongSearchError, resolve_card, search_song
from wxbot_framework.music import MusicCard
from wxbot_framework.sdk import Message


def song_payload():
    return {"result": {"songs": [{
        "id": 186016, "name": "晴天",
        "artists": [{"name": "周杰伦"}],
        "album": {"picUrl": "https://p1.music.126.net/cover.jpg"},
    }]}}


class SearchTests(unittest.TestCase):
    def test_search_reads_first_named_song(self):
        with patch("plugins.request_song.search._open", return_value=song_payload()):
            self.assertEqual(search_song("晴天"),
                             (186016, "晴天", "周杰伦", "https://p1.music.126.net/cover.jpg"))

    def test_missing_song_and_unplayable_url_are_user_errors(self):
        with patch("plugins.request_song.search._open", return_value={"result": {"songs": []}}):
            with self.assertRaises(SongSearchError):
                search_song("没有这首")
        responses = [
            song_payload(),
            {"data": [{"id": 186016, "url": None}]},
        ]
        with patch("plugins.request_song.search._open", side_effect=responses):
            with self.assertRaises(SongSearchError) as raised:
                resolve_card("晴天")
        self.assertIn("拿不到可播放地址", str(raised.exception))

    def test_resolve_card_uses_player_url_and_lyric(self):
        responses = [
            song_payload(),
            {"data": [{"id": 186016, "url": "https://m10.music.126.net/song.mp3"}]},
            {"lrc": {"lyric": "故事的小黄花"}},
        ]
        with patch("plugins.request_song.search._open", side_effect=responses):
            card = resolve_card("晴天")
        self.assertEqual(card, MusicCard(
            "晴天", "周杰伦", "https://music.163.com/song?id=186016",
            "https://m10.music.126.net/song.mp3",
            "https://p1.music.126.net/cover.jpg", "故事的小黄花"))


class PluginTests(unittest.TestCase):
    def setUp(self):
        self.plugin = Plugin()
        self.ctx = SimpleNamespace(config={}, reply=Mock(), reply_music=Mock(return_value=True))
        self.plugin.on_load(self.ctx)

    def message(self, text, chat="filehelper"):
        return Message(text, chat, sender_id="wxid_user", session_id="s1", received_at=10)

    def test_usage_and_card_send(self):
        self.plugin.on_message(self.message(COMMAND), self.ctx)
        self.ctx.reply.assert_called_once()
        self.assertEqual(self.ctx.reply.call_args.args[1], USAGE)
        card = MusicCard("晴天", "周杰伦", "https://music.163.com/song?id=186016",
                         "https://m10.music.126.net/song.mp3")
        with patch("plugins.request_song.resolve_card", return_value=card), \
                patch("plugins.request_song.time.monotonic", return_value=10):
            self.plugin.on_message(self.message("/点歌 晴天"), self.ctx)
        self.ctx.reply_music.assert_called_once()
        self.assertEqual(self.ctx.reply_music.call_args.args[1], card)

    def test_search_failure_replies_text_and_does_not_send_card(self):
        with patch("plugins.request_song.resolve_card", side_effect=SongSearchError("没有找到歌曲 晴天")), \
                patch("plugins.request_song.time.monotonic", return_value=10):
            self.plugin.on_message(self.message("/点歌 晴天"), self.ctx)
        self.ctx.reply_music.assert_not_called()
        self.assertEqual(self.ctx.reply.call_args.args[1], "没有找到歌曲 晴天")
