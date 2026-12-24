"""音乐卡片原生 ABI 和参数边界；不连接微信。"""
import ctypes as c
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
NATIVE = ROOT / "native"
sys.path[:0] = [str(ROOT), str(NATIVE)]

from run_selftest import MusicConfig, TEXT_DLL, run
from wxbot_framework.music import MusicCard, music_xml


ACCOUNT = "wxid_music_bot"
CARD = MusicCard("晴天", "周杰伦", "https://music.163.com/song?id=186016",
                 "https://m10.music.126.net/song.mp3")


class MusicNativeAbiTests(unittest.TestCase):
    def test_music_config_matches_native_layout(self):
        self.assertEqual(c.sizeof(MusicConfig), 17824)
        self.assertEqual(MusicConfig.account.offset, 1688)
        self.assertEqual(MusicConfig.xml.offset, 1816)
        self.assertEqual(MusicConfig.send.offset, 17816)
        self.assertEqual(MusicConfig.reserved.offset, 17820)

    def test_music_send_cannot_mix_with_text_or_files(self):
        xml = music_xml(CARD)
        with self.assertRaises(ValueError):
            run("--dispatch", bridge_path=TEXT_DLL, music_xml=xml, file_path="a.txt",
                account=ACCOUNT, text="music")
        with self.assertRaises(ValueError):
            run("--dispatch", bridge_path=TEXT_DLL, music_probe=True, account=ACCOUNT, text="music")

    def test_invalid_music_xml_never_opens_wechat(self):
        with patch("run_selftest.K.OpenProcess") as open_process:
            with self.assertRaises(ValueError):
                run("--dispatch", bridge_path=TEXT_DLL, music_xml="<appmsg></appmsg>",
                    account=ACCOUNT, text="music", target="filehelper")
            open_process.assert_not_called()


@unittest.skipUnless(sys.platform == "win32", "Windows 编译后导出 ABI")
class MusicCompiledAbiTests(unittest.TestCase):
    def test_exports_reject_null_and_wrong_modes_without_weixin(self):
        import pefile
        with pefile.PE(str(TEXT_DLL)) as pe:
            exports = {entry.name for entry in pe.DIRECTORY_ENTRY_EXPORT.symbols}
        self.assertTrue({b"WxSendMusic", b"WxInspectMusic"}.issubset(exports))
        bridge = c.WinDLL(str(TEXT_DLL))
        kernel = c.WinDLL("kernel32", use_last_error=True)
        kernel.FreeLibrary.argtypes = [c.c_void_p]
        kernel.FreeLibrary.restype = c.c_int
        try:
            for name, mode in (("WxSendMusic", 1), ("WxInspectMusic", 0)):
                function = getattr(bridge, name)
                function.argtypes = [c.c_void_p]
                function.restype = c.c_uint32
                self.assertEqual(function(None), 87)
                config = MusicConfig()
                config.size, config.pid = c.sizeof(config), os.getpid()
                config.text, config.target, config.account = b"music", b"filehelper", ACCOUNT.encode()
                config.xml = music_xml(CARD).encode("utf-8")
                config.send = 1 - mode
                self.assertEqual(function(c.byref(config)), 87)
        finally:
            kernel.FreeLibrary(bridge._handle)
