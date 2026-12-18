"""战力查询：按英雄和区回复金标、银标、铜标最低战力地区。"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import http.client
import json
import os
from pathlib import Path
import tempfile
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

from wxbot_framework.phrase import phrase_text
from wxbot_framework.quoted import QuoteError
from wxbot_framework.sdk import CapabilityError
from wxbot_framework.token_usage import open_usage


TOKEN = "/战力查询"
ENDPOINT = "https://www.sapi.run/hero/select.php"
USER_AGENT = "helper-hero-power"
TIMEOUT = 8
MAX_BYTES = 64 * 1024
USAGE_TEXT = "用法：/战力查询 英雄名 [区]\n例如：/战力查询 孙悟空 安卓Q区"
MISSING_TEXT = "没有找到这个英雄。"
FAILURE_TEXT = "战力查询暂时失败，请稍后再试。"
LABELS = {
    "aqq": "安卓Q区",
    "awx": "安卓微区",
    "iqq": "iosQ区",
    "iwx": "ios微区",
}
_ALIAS_GROUPS = {
    "aqq": ("aqq", "aq", "安q", "安q区", "安卓q", "安卓q区", "安卓qq", "安卓qq区", "安卓扣扣", "安卓扣扣区",
            "androidq", "androidqq"),
    "awx": ("awx", "安微", "安微区", "安wx", "安wx区", "安卓微区", "安卓微信", "安卓微信区", "安卓wx", "安卓wx区"),
    "iqq": ("iqq", "iq", "iosq", "iosq区", "iosqq", "iosqq区", "苹果q", "苹果q区", "苹果qq", "苹果qq区",
            "苹果扣扣", "苹果扣扣区", "iphoneq", "iphoneqq"),
    "iwx": ("iwx", "ios微区", "ios微信", "ios微信区", "ioswx", "ioswx区", "苹果微区", "苹果微信", "苹果微信区",
            "苹果wx", "苹果wx区", "iphone微区", "iphone微信区"),
}
_INCOMPLETE = frozenset({"安卓", "安卓区", "苹果", "苹果区", "ios", "ios区", "iphone", "android"})


class _Usage:
    pass


USAGE = _Usage()


class NotFound(Exception):
    pass


class QueryFailure(Exception):
    pass


@dataclass(frozen=True)
class PowerQuery:
    hero: str
    platform: str


@dataclass(frozen=True)
class PowerRanks:
    name: str
    province: str
    province_power: int
    city: str
    city_power: int
    area: str
    area_power: int


def _regions():
    exact = {}
    for code, names in _ALIAS_GROUPS.items():
        for name in names:
            exact[name] = code
    suffixes = [(name, code) for name, code in exact.items()]
    suffixes.extend((name, "aqq") for name in _INCOMPLETE)
    suffixes.sort(key=lambda item: len(item[0]), reverse=True)
    return exact, tuple(suffixes)


_EXACT, _SUFFIXES = _regions()


def normalize_region(token):
    folded = unicodedata.normalize("NFKC", token).casefold()
    return "".join(ch for ch in folded if not ch.isspace())


def normalize_hero(hero):
    """中文括号和英文括号查的是同一个英雄。接口用的是英文括号。"""
    return hero.replace("（", "(").replace("）", ")")


def _valid_hero(hero):
    if not isinstance(hero, str) or not 1 <= len(hero) <= 32:
        return False
    return not any(unicodedata.category(ch).startswith("C") for ch in hero)


def _query(hero, platform):
    hero = normalize_hero(hero)
    if _valid_hero(hero):
        return PowerQuery(hero, platform)
    return USAGE


def _strip_suffix(normalized):
    for suffix, platform in _SUFFIXES:
        if len(normalized) > len(suffix) and normalized.endswith(suffix):
            return normalized[:-len(suffix)], platform
    return None


def parse_command(text):
    if not isinstance(text, str):
        return None
    stripped = text.strip()
    if not stripped.startswith(TOKEN):
        return None
    parts = stripped[len(TOKEN):].split()
    if not parts:
        return USAGE
    last = normalize_region(parts[-1])
    platform = _EXACT.get(last)
    if platform is None and last in _INCOMPLETE:
        platform = "aqq"
    if platform is not None:
        return _query(" ".join(parts[:-1]), platform)
    if len(parts) == 1:
        glued = _strip_suffix(normalize_region(parts[0]))
        if glued is not None:
            return _query(*glued)
    return _query(" ".join(parts), "aqq")


def _phrase(ctx, ranks, platform):
    facts = (ranks.name, LABELS[platform], ranks.province, ranks.city, ranks.area,
             str(ranks.province_power), str(ranks.city_power), str(ranks.area_power))
    usage = None
    path = getattr(ctx, "_usage_path", None)
    if path is not None:
        try:
            usage = open_usage(path)
        except (OSError, ValueError):
            usage = None
    return phrase_text(getattr(ctx, "phrase_config_path", None), facts, usage, ctx.logger)


def _count_map(value):
    if not isinstance(value, dict):
        return False
    for key, count in value.items():
        if not isinstance(key, str) or type(count) is not int or count < 0:
            return False
    return True


def _room_counts(value):
    if not isinstance(value, dict):
        return False
    return all(isinstance(room, str) and _count_map(counts) for room, counts in value.items())


class _Quota:
    def __init__(self, path, today):
        self.path = None if path is None else Path(path)
        self.today = today
        self._memory = None

    def allows(self, room, sender, limit):
        return self._load()["counts"].get(room, {}).get(sender, 0) < limit

    def add(self, room, sender):
        book = self._load()
        counts = {key: dict(value) for key, value in book["counts"].items()}
        room_counts = counts.setdefault(room, {})
        room_counts[sender] = room_counts.get(sender, 0) + 1
        self._write({"day": book["day"], "counts": counts})

    def _load(self):
        day = self.today().isoformat()
        if self.path is None:
            if (self._memory is None or self._memory.get("day") != day or
                    not _room_counts(self._memory.get("counts"))):
                self._memory = {"day": day, "counts": {}}
            return self._memory
        data = self._read()
        counts = data.get("counts") if isinstance(data, dict) else None
        if not isinstance(data, dict) or data.get("day") != day or not _room_counts(counts):
            return {"day": day, "counts": {}}
        return {"day": day, "counts": dict(counts)}

    def _read(self):
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, UnicodeError, json.JSONDecodeError):
            return None

    def _write(self, book):
        if self.path is None:
            self._memory = {"day": book["day"], "counts": dict(book["counts"])}
            return
        path = self.path
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            fd, temporary = tempfile.mkstemp(prefix=".hero-power-", suffix=".tmp", dir=path.parent)
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as output:
                output.write(json.dumps(book, ensure_ascii=False, indent=2) + "\n")
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, path)
            temporary = None
        finally:
            if temporary is not None:
                Path(temporary).unlink(missing_ok=True)


def _power(value):
    if type(value) is int:
        return value
    if isinstance(value, str) and value.isascii() and value.isdigit():
        return int(value)
    raise ValueError


def _place(value):
    if not isinstance(value, str) or not value or any(unicodedata.category(ch).startswith("C") for ch in value):
        raise ValueError
    return value


def _ranks(payload):
    if not isinstance(payload, dict) or type(payload.get("code")) is not int:
        raise ValueError
    if payload["code"] == 400 and payload.get("data") is None and payload.get("msg") == "未找到相关结果":
        raise NotFound
    if payload["code"] != 200 or not isinstance(payload.get("data"), dict):
        raise ValueError
    data = payload["data"]
    return PowerRanks(
        name=_place(data.get("name")),
        province=_place(data.get("province")),
        province_power=_power(data.get("provincePower")),
        city=_place(data.get("city")),
        city_power=_power(data.get("cityPower")),
        area=_place(data.get("area")),
        area_power=_power(data.get("areaPower")),
    )


def _url(hero, platform):
    if platform not in LABELS:
        raise QueryFailure
    query = urllib.parse.urlencode((("hero", hero), ("type", platform)))
    url = ENDPOINT + "?" + query
    parts = urllib.parse.urlsplit(url)
    pairs = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    if (parts.scheme != "https" or parts.hostname != "www.sapi.run" or parts.port not in (None, 443) or
            parts.username or parts.password or parts.fragment or parts.path != "/hero/select.php" or
            [key for key, _ in pairs] != ["hero", "type"] or pairs != [("hero", hero), ("type", platform)]):
        raise QueryFailure
    return url


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def fetch_ranks(query: PowerQuery) -> PowerRanks:
    request = urllib.request.Request(
        _url(query.hero, query.platform),
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        method="GET",
    )
    try:
        with urllib.request.build_opener(_NoRedirect()).open(request, timeout=TIMEOUT) as response:
            status = response.status if hasattr(response, "status") else response.getcode()
            if status != 200:
                raise QueryFailure
            raw = response.read(MAX_BYTES + 1)
    except QueryFailure:
        raise
    except urllib.error.HTTPError as error:
        error.close()
        raise QueryFailure from None
    except (OSError, TimeoutError, urllib.error.URLError, http.client.HTTPException):
        raise QueryFailure from None
    if not isinstance(raw, (bytes, bytearray)) or len(raw) > MAX_BYTES:
        raise QueryFailure
    try:
        return _ranks(json.loads(bytes(raw).decode("utf-8")))
    except NotFound:
        raise
    except (UnicodeError, json.JSONDecodeError, ValueError, TypeError, KeyError):
        raise QueryFailure from None


def _sender(message):
    sender = getattr(message, "sender_id", "")
    if isinstance(sender, str) and sender:
        return sender
    return "unknown"


def _can_mention(message):
    sender = getattr(message, "sender_id", "")
    room = getattr(message, "chat_id", "")
    return bool(getattr(message, "is_group", False) and isinstance(sender, str) and sender
                and isinstance(room, str) and room.endswith("@chatroom"))


def _reply(ctx, message, text):
    try:
        return ctx.reply_quote(message, text)
    except (QuoteError, CapabilityError, ValueError):
        ctx.logger.info("无法引用原消息，改为艾特")
    if _can_mention(message):
        try:
            return ctx.reply_at(message, text)
        except (CapabilityError, ValueError):
            ctx.logger.info("无法艾特，改为普通文字")
    else:
        ctx.logger.info("无法艾特，改为普通文字")
    return ctx.reply(message, text)


def _rules(ctx, message):
    options = {}
    members = getattr(ctx, "_members", None)
    if getattr(message, "is_group", False) and members is not None:
        loaded = members.plugin_options(message.chat_id, "hero_power")
        if isinstance(loaded, dict):
            options = loaded
    limit = options.get("daily_limit", 10)
    if type(limit) is not int or not 1 <= limit <= 200:
        limit = 10
    admins = options.get("admins", ())
    if not isinstance(admins, (list, tuple)) or any(not isinstance(item, str) for item in admins):
        admins = ()
    return limit, frozenset(admins)


class Plugin:
    def on_load(self, ctx):
        self.today = date.today
        usage = getattr(ctx, "_usage_path", None)
        path = None if usage is None else Path(usage).parent / "hero_power.json"
        self.quota = _Quota(path, lambda: self.today())

    def on_message(self, message, ctx):
        if message.type != 1 or message.is_self or message.data.get("bot_generated"):
            return
        parsed = parse_command(message.text)
        if parsed is None:
            return
        if parsed is USAGE:
            _reply(ctx, message, USAGE_TEXT)
            return
        limit, admins = _rules(ctx, message)
        sender = _sender(message)
        exempt = sender in admins
        if not exempt and not self.quota.allows(message.chat_id, sender, limit):
            _reply(ctx, message, f"你今天的{limit}次战力查询已用完")
            return
        try:
            ranks = fetch_ranks(parsed)
        except NotFound:
            _reply(ctx, message, MISSING_TEXT)
            return
        except QueryFailure:
            ctx.logger.warning("战力查询失败")
            _reply(ctx, message, FAILURE_TEXT)
            return
        if _reply(ctx, message, _phrase(ctx, ranks, parsed.platform)) is not False and not exempt:
            self.quota.add(message.chat_id, sender)
