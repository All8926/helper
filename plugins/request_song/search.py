"""网易云搜歌和取播放地址。只访问固定音乐接口，不携带微信账号或聊天内容。"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

from wxbot_framework.music import MusicCard, MusicError

USER_AGENT = "Mozilla/5.0 helper-request-song"
TIMEOUT = 10
MAX_BYTES = 256 * 1024
SEARCH_URL = "https://music.163.com/api/search/get/web"
DETAIL_URL = "https://music.163.com/api/song/detail/"
PLAYER_URL = "https://music.163.com/api/song/enhance/player/url"
LYRIC_URL = "https://music.163.com/api/song/lyric"


class SongSearchError(RuntimeError):
    """搜歌失败，消息可以回给用户。"""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _open(url, data=None):
    request = urllib.request.Request(
        url,
        data=data,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            "Referer": "https://music.163.com/",
        },
        method="POST" if data is not None else "GET",
    )
    try:
        with urllib.request.build_opener(_NoRedirect()).open(request, timeout=TIMEOUT) as response:
            status = response.status if hasattr(response, "status") else response.getcode()
            if status != 200:
                raise SongSearchError("音乐接口暂时不可用")
            raw = response.read(MAX_BYTES + 1)
    except SongSearchError:
        raise
    except urllib.error.HTTPError as error:
        error.close()
        raise SongSearchError("音乐接口暂时不可用") from None
    except (OSError, TimeoutError, urllib.error.URLError):
        raise SongSearchError("音乐接口暂时不可用") from None
    if not isinstance(raw, (bytes, bytearray)) or len(raw) > MAX_BYTES:
        raise SongSearchError("音乐接口返回过大")
    try:
        payload = json.loads(bytes(raw).decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        raise SongSearchError("音乐接口返回无法解析") from None
    if not isinstance(payload, dict):
        raise SongSearchError("音乐接口返回无法解析")
    return payload


def _artists(song):
    rows = song.get("artists") or song.get("ar") or ()
    names = []
    if isinstance(rows, list):
        for item in rows:
            name = item.get("name") if isinstance(item, dict) else None
            if isinstance(name, str) and name.strip():
                names.append(name.strip())
    return " / ".join(names) or "未知歌手"


def _cover(song):
    album = song.get("album") if isinstance(song.get("album"), dict) else song.get("al")
    if isinstance(album, dict):
        for key in ("picUrl", "blurPicUrl", "pic_str"):
            value = album.get(key)
            if isinstance(value, str) and value.startswith(("https://", "http://")):
                return value
    return ""


def search_song(query):
    if not isinstance(query, str) or not query.strip() or len(query.strip()) > 80:
        raise SongSearchError("请发送 /点歌 歌名")
    keyword = query.strip()
    query = urllib.parse.urlencode({"s": keyword, "type": 1, "limit": 5, "offset": 0})
    payload = _open(SEARCH_URL + "?" + query)
    result = payload.get("result") if isinstance(payload.get("result"), dict) else {}
    songs = result.get("songs") if isinstance(result.get("songs"), list) else []
    for song in songs:
        if isinstance(song, dict) and type(song.get("id")) is int and song["id"] > 0:
            title = song.get("name")
            if isinstance(title, str) and title.strip():
                return song["id"], title.strip(), _artists(song), _cover(song)
    raise SongSearchError(f"没有找到歌曲 {keyword}")


def _player_url(song_id):
    query = urllib.parse.urlencode({"ids": json.dumps([song_id]), "br": 128000})
    payload = _open(PLAYER_URL + "?" + query)
    rows = payload.get("data") if isinstance(payload.get("data"), list) else []
    if not rows or not isinstance(rows[0], dict):
        return ""
    url = rows[0].get("url")
    if isinstance(url, str) and url.startswith("http://"):
        url = "https://" + url[len("http://"):]
    return url if isinstance(url, str) else ""


def _lyric(song_id):
    query = urllib.parse.urlencode({"id": song_id, "lv": 1, "kv": 1, "tv": -1})
    try:
        payload = _open(LYRIC_URL + "?" + query)
    except SongSearchError:
        return ""
    block = payload.get("lrc") if isinstance(payload.get("lrc"), dict) else {}
    lyric = block.get("lyric")
    return lyric.strip() if isinstance(lyric, str) else ""


def _detail_cover(song_id, fallback):
    if fallback:
        return fallback
    query = urllib.parse.urlencode({"ids": f"[{song_id}]"})
    try:
        payload = _open(DETAIL_URL + "?" + query)
    except SongSearchError:
        return ""
    songs = payload.get("songs") if isinstance(payload.get("songs"), list) else []
    if songs and isinstance(songs[0], dict):
        return _cover(songs[0])
    return ""


def resolve_card(query):
    song_id, title, singer, cover = search_song(query)
    audio_url = _player_url(song_id)
    if not audio_url.startswith(("https://", "http://")):
        raise SongSearchError(f"找到了 {title}，但当前拿不到可播放地址")
    page_url = f"https://music.163.com/song?id={song_id}"
    try:
        return MusicCard(title, singer, page_url, audio_url, _detail_cover(song_id, cover), _lyric(song_id))
    except MusicError as error:
        raise SongSearchError("歌曲信息不完整，无法生成音乐卡片") from error
