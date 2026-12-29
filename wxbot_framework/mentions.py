"""真实群艾特名单来自微信 msgsource，不凭可见昵称猜测目标。"""
import re
from xml.etree import ElementTree

from .account import validate_account


def parse_at_members(source):
    if not isinstance(source, str) or len(source) > 4095 or "<!DOCTYPE" in source.upper() or "<!ENTITY" in source.upper():
        return ()
    try:
        root = ElementTree.fromstring(source)
    except (ElementTree.ParseError, ValueError):
        return ()
    node = root if root.tag == "atuserlist" else root.find(".//atuserlist")
    if node is None or not node.text:
        return ()
    result = []
    for value in node.text.split(","):
        value = value.strip()
        try:
            validate_account(value)
        except ValueError:
            continue
        if value not in result:
            result.append(value)
    return tuple(result)


_LABEL = re.compile(r"@([^@\r\n\u2005]+)\u2005")


def one_line(text):
    """空白合成一个空格，保留 @名字 后面的 U+2005。str.split 会把它也当空白吃掉，之后就认不出艾特了。"""
    return re.sub(r"[^\S\u2005]+", " ", text or "").strip(" ")


def strip_at_labels(text):
    return _LABEL.sub("", text).strip()


def bot_at_label(text, at_members, account, names=()):
    """正文里哪个 @名字 指的是机器人。微信按正文顺序给出被艾特的人，对不上时再比名字。"""
    labels = _LABEL.findall(text)
    if account not in at_members or not labels:
        return ""
    if len(labels) == len(at_members):
        return labels[list(at_members).index(account)]
    return next((label for label in labels if label in names), "")


def readable_at(text, bot_label=""):
    """艾特机器人的写成 @你，艾特别人的保留名字。"""
    return _LABEL.sub(lambda found: "@你 " if bot_label and found[1] == bot_label else f"@{found[1]} ", text).strip()


def names_someone_else(text, bot_label=""):
    return any(label != bot_label for label in _LABEL.findall(text))
