"""音乐卡片发送走后端 XML，不连接微信。"""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from wxbot_framework.music import MusicCard, music_xml
from wxbot_framework.sdk import CapabilityError, Message, PluginContext, ServiceFacade


class MusicSendTests(unittest.TestCase):
    def setUp(self):
        self.backend = Mock(session_id="first")
        self.backend.send_music.return_value = True
        self.service = ServiceFacade(text_delay={"enabled": False})
        self.service.bind(self.backend)
        self.addCleanup(self.service.close)
        self.context = PluginContext("test", {}, self.service, {"music.send"})
        self.card = MusicCard("晴天", "周杰伦", "https://music.163.com/song?id=186016",
                              "https://m10.music.126.net/song.mp3")

    def test_plugin_send_music_passes_xml_to_backend(self):
        self.assertTrue(self.context.send_music("filehelper", self.card))
        self.backend.send_music.assert_called_once_with("filehelper", music_xml(self.card))

    def test_missing_capability_or_backend_is_rejected(self):
        bare = PluginContext("test", {}, self.service, set())
        with self.assertRaises(CapabilityError):
            bare.send_music("filehelper", self.card)
        self.backend.send_music = None
        with self.assertRaises(CapabilityError):
            self.service.send_music("filehelper", self.card)

    def test_reply_music_uses_message_session(self):
        message = Message("/点歌 晴天", "filehelper", session_id="first")
        self.assertTrue(self.context.reply_music(message, self.card))
        stale = Message("/点歌 晴天", "filehelper", session_id="old")
        with self.assertRaises(RuntimeError):
            self.context.reply_music(stale, self.card)
