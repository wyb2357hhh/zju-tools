"""Bounded, read-only excerpts. The original text remains available via cc98_topic."""
import html
import re
from urllib.parse import urlsplit, urlunsplit

# Forum markup can include nested UBB quotes, HTML blockquotes and Markdown quotes.
_BLOCK = re.compile(r"\[(/?)quote(?:=[^\]\n]{0,384})?\]|<(/?)blockquote\b[^>]{0,384}>", re.I)
_MD = re.compile(r"^[ \t]{0,3}>[ \t]?(.*)$")
_LINK = re.compile(
    r"""(?i)(?<![a-z0-9_/])(?:https?://|//(?:www\.)?cc98\.org/|/topic/\d+)[^\s<>\[\]"'，。；：、！“”（）【】]*"""
)
_TOPIC = re.compile(r"https://www\.cc98\.org/topic/([1-9][0-9]{0,9})")
_TAG = re.compile(r"\[/?(?:b|i|u|s|font|size|color|align|url|list|li|\*|table|tr|th|td|img|upload|audio|video|del|center|md|code|pre|quote)(?:=[^\]\n]{0,2048})?\]", re.I)
_HTML = re.compile(r"</?(?:a|p|h[1-6]|span|strong|em|i|b|blockquote|div|li|ul|ol|font|code|details|summary|table|tr|td|th)\b[^>]{0,2048}>", re.I)


def is_restricted(row):
    return any(row.get(k) for k in ("isDeleted", "isAllowedOnly", "allowedViewers", "isPrivate"))


def is_readable(row):
    return (isinstance(row, dict) and not is_restricted(row)
            and isinstance(row.get("content"), str) and bool(row["content"].strip()))


def _clean(s):
    s = re.sub(r"(?i)<br\s*/?>|</(?:p|div|li|tr)>|\[br\]", "\n", s)
    s = _HTML.sub("", _TAG.sub("", s))
    s = re.sub(r"(?i)\[ac(?:[:=][^\]\n]{1,45}|[0-9]{1,4})\]", "", s)
    s = re.sub(r"[\t ]+", " ", s)
    return re.sub(r"\n(?:[ \t]*\n){2,}", "\n\n", s).strip()


def _links(s):
    found = []
    for hit in _LINK.finditer(s):
        raw = hit.group(0).rstrip(".,;:!?*~|")
        excess = min(len(raw) - len(raw.rstrip(")")), raw.count(")") - raw.count("("))
        if excess > 0:
            raw = raw[:-excess]
        if raw.startswith("//"):
            raw = "https:" + raw
        elif raw.startswith("/"):
            raw = "https://www.cc98.org" + raw
        try:
            parts = urlsplit(raw)
            if not parts.hostname or parts.username is not None or len(raw) > 1000:
                continue
            if parts.hostname.lower() in ("www.cc98.org", "cc98.org"):
                m = re.fullmatch(r"/topic/([1-9]\d{0,9})(?:/\d+)?/?", parts.path, re.I)
                if m:
                    raw = "https://www.cc98.org/topic/" + m[1]
            # Keep useful public permalinks. Do not surface auth or signed query parameters.
            if re.search(r"(?i)(?:^|[&?#])(?:[\w-]*token|code|password|secret|session|sig|signature|key)=", raw):
                raw = urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
        except ValueError:
            continue
        if raw not in found:
            found.append(raw)
        if len(found) >= 128:
            break
    return sorted(found, key=lambda link: _TOPIC.fullmatch(link) is None)[:16]


def linked_topics(content):
    """The post may mention earlier topics far below the displayed excerpt."""
    source = html.unescape(content.replace("\r\n", "\n").replace("\r", "\n"))
    body, _ = _separate_blocks(source)
    return [int(m[1]) for link in _links(body)
            if (m := _TOPIC.fullmatch(link)) and int(m[1]) <= 2_147_483_647]


def _separate_blocks(text):
    own, quotes = [], []
    start = 0
    depth = 0
    for token in _BLOCK.finditer(text):
        if token[1] or token[2]:
            if depth:
                depth -= 1
                if depth == 0:
                    quotes.append(text[start:token.start()])
                    start = token.end()
        else:
            if depth == 0:
                own.append(text[start:token.start()])
                start = token.end()
            depth += 1
    # Preserve an unclosed block instead of losing everything after a malformed tag.
    own.append(text[start:])
    lines = []
    current = []
    fence = None
    for line in "\n".join(own).splitlines():
        marker = line.strip()[:3]
        if marker in (chr(96) * 3, "~~~") and fence in (None, marker):
            fence = marker if not fence else None
        match = _MD.match(line) if not fence else None
        if match:
            current.append(match[1])
        else:
            if current:
                quotes.append("\n".join(current))
                current = []
            lines.append(line)
    if current:
        quotes.append("\n".join(current))
    return "\n".join(lines), quotes


def parse_content(content):
    if not isinstance(content, str):
        content = ""
    source = html.unescape(content.replace("\r\n", "\n").replace("\r", "\n"))
    raw, blocks = _separate_blocks(source)
    quotes = [cleaned for block in blocks if (cleaned := _clean(block))]
    return {"content": _clean(raw), "quotes": quotes, "links": _links(raw)}


def summarize(row, *, limit):
    if not is_readable(row):
        return {}
    parsed = parse_content(row["content"])
    body, quotes, links = (parsed[k] for k in ("content", "quotes", "links"))
    # Quotes get a separate, small budget so repeated replies do not crowd out new evidence.
    qmax = min(170, max(32, limit // 5)) if body else min(600, max(50, limit // 2))
    result = {k: row[k] for k in ("id", "floor", "time", "isLZ", "likeCount") if k in row}
    if row.get("lastUpdateTime") and row.get("lastUpdateTime") != row.get("time"):
        result["editedAt"] = row["lastUpdateTime"]
    result.update(content=body[:limit], quotes=[s[:qmax] for s in quotes[:2]],
                  links=links[:6], truncated=(len(body) > limit or len(quotes) > 2 or
                  any(len(s) > qmax for s in quotes[:2]) or len(links) > 6))
    if len(quotes) > 2:
        result["quoteBlocks"] = len(quotes)
    return result
