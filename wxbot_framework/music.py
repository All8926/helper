"""音乐卡片的字段校验和微信 appmsg XML。不搜索歌曲，也不发送消息。"""
from __future__ import annotations

from dataclasses import dataclass
from html import escape
from urllib.parse import urlsplit

APP_ID = "wx8dd6ecd81906fd84"
APPMSG_TYPE = 3
MAX_TITLE = 120
MAX_SINGER = 120
MAX_LYRIC = 4000
MAX_URL = 2000
MAX_XML = 16000


class MusicError(ValueError):
    """卡片字段不合法。"""


def _text(value, name, limit, *, allow_empty=False):
    if not isinstance(value, str):
        raise MusicError(f"{name} 必须是字符串")
    text = value.strip()
    if "\0" in text or any(ord(ch) < 32 and ch not in "\t\n\r" for ch in text):
        raise MusicError(f"{name} 含有非法字符")
    if not text and not allow_empty:
        raise MusicError(f"{name} 不能为空")
    if len(text) > limit:
        raise MusicError(f"{name} 超过长度上限")
    return text


def _https_url(value, name, *, allow_empty=False):
    text = _text(value, name, MAX_URL, allow_empty=allow_empty)
    if not text:
        return ""
    parts = urlsplit(text)
    if parts.scheme not in ("https", "http") or not parts.hostname or parts.username or parts.password:
        raise MusicError(f"{name} 必须是不含账号信息的 http 或 https 地址")
    return text


@dataclass(frozen=True)
class MusicCard:
    title: str
    singer: str
    page_url: str
    audio_url: str
    cover_url: str = ""
    lyric: str = ""
    app_id: str = APP_ID

    def __post_init__(self):
        object.__setattr__(self, "title", _text(self.title, "歌名", MAX_TITLE))
        object.__setattr__(self, "singer", _text(self.singer, "歌手", MAX_SINGER))
        object.__setattr__(self, "page_url", _https_url(self.page_url, "歌曲页面"))
        object.__setattr__(self, "audio_url", _https_url(self.audio_url, "播放地址"))
        object.__setattr__(self, "cover_url", _https_url(self.cover_url, "封面", allow_empty=True))
        object.__setattr__(self, "lyric", _text(self.lyric, "歌词", MAX_LYRIC, allow_empty=True))
        object.__setattr__(self, "app_id", _text(self.app_id, "AppID", 32))


def music_xml(card: MusicCard) -> str:
    """生成对方可见的音乐分享 XML。播放地址为空的卡片不能生成。"""
    if not isinstance(card, MusicCard):
        raise MusicError("音乐卡片类型不正确")
    xml = (
        f'<appmsg appid="{escape(card.app_id, quote=True)}" sdkver="0">'
        f"<title>{escape(card.title)}</title>"
        f"<des>{escape(card.singer)}</des>"
        "<action>view</action>"
        f"<type>{APPMSG_TYPE}</type>"
        "<showtype>0</showtype><content/>"
        f"<url>{escape(card.page_url)}</url>"
        f"<dataurl>{escape(card.audio_url)}</dataurl>"
        f"<lowurl>{escape(card.page_url)}</lowurl>"
        f"<lowdataurl>{escape(card.audio_url)}</lowdataurl>"
        "<recorditem/>"
        f"<thumburl>{escape(card.cover_url)}</thumburl>"
        "<messageaction/><laninfo/><extinfo/><sourceusername/><sourcedisplayname/>"
        f"<songlyric>{escape(card.lyric)}</songlyric>"
        "<commenturl/>"
        "<appattach><totallen>0</totallen><attachid/><emoticonmd5/><fileext/><aeskey/></appattach>"
        "<webviewshared><publisherId/><publisherReqId>0</publisherReqId></webviewshared>"
        "<weappinfo><pagepath/><username/><appid/><appservicetype>0</appservicetype></weappinfo>"
        "<websearch/>"
        f"<songalbumurl>{escape(card.cover_url)}</songalbumurl>"
        "</appmsg>"
    )
    if len(xml.encode("utf-8")) >= MAX_XML:
        raise MusicError("音乐卡片 XML 超过长度上限")
    return xml


def validate_send_xml(xml):
    """发送前核对原生入口需要的音乐卡片 XML。"""
    if not isinstance(xml, str):
        raise MusicError("音乐卡片 XML 必须是字符串")
    encoded = xml.encode("utf-8")
    if not encoded or len(encoded) >= MAX_XML or "\0" in xml:
        raise MusicError("音乐卡片 XML 超过长度上限")
    if (not xml.startswith("<appmsg") or f"<type>{APPMSG_TYPE}</type>" not in xml or
            APP_ID not in xml or "</appmsg>" not in xml):
        raise MusicError("音乐卡片 XML 不是可发送的网易云卡片")
    if any(ord(ch) < 32 and ch not in "\t\n\r" for ch in xml):
        raise MusicError("音乐卡片 XML 含有非法字符")
    return xml
