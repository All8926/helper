"""音乐卡片字段和 XML 的可观察结果。"""
import unittest

from wxbot_framework.music import MusicCard, MusicError, music_xml, validate_send_xml


class MusicCardTests(unittest.TestCase):
    def card(self, **changes):
        values = dict(title="晴天", singer="周杰伦",
                      page_url="https://music.163.com/song?id=186016",
                      audio_url="https://m10.music.126.net/example.mp3",
                      cover_url="https://p1.music.126.net/cover.jpg",
                      lyric="故事的小黄花")
        values.update(changes)
        return MusicCard(**values)

    def test_xml_contains_playable_music_fields(self):
        xml = music_xml(self.card())
        self.assertIn("<type>76</type>", xml)
        self.assertIn("<title>晴天</title>", xml)
        self.assertIn("<des>周杰伦</des>", xml)
        self.assertIn("<dataurl>https://m10.music.126.net/example.mp3</dataurl>", xml)
        self.assertIn("<songalbumurl>https://p1.music.126.net/cover.jpg</songalbumurl>", xml)
        self.assertIn('appid="wx8dd6ecd81906fd84"', xml)

    def test_xml_escapes_markup_in_title(self):
        xml = music_xml(self.card(title='晴天 <live> & "夏"'))
        self.assertIn("<title>晴天 &lt;live&gt; &amp; &quot;夏&quot;</title>", xml)
        self.assertNotIn("<live>", xml)

    def test_rejects_empty_play_url_and_non_http_cover(self):
        with self.assertRaises(MusicError):
            self.card(audio_url="")
        with self.assertRaises(MusicError):
            self.card(cover_url="javascript:alert(1)")

    def test_validate_send_xml_accepts_generated_card(self):
        xml = music_xml(self.card())
        self.assertEqual(validate_send_xml(xml), xml)

    def test_validate_send_xml_rejects_plain_text(self):
        with self.assertRaises(MusicError):
            validate_send_xml("晴天")
