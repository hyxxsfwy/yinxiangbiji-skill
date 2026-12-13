"""为 ENML 转换和导出缓存校验统一缺协议外链规则。
仅识别带路径的常见网站域名，保留本地路径、显式协议及代码示例。
"""
from __future__ import annotations

import html
import re
from html.parser import HTMLParser
from urllib.parse import urlsplit

_WEB_TLDS = frozenset({"com", "org", "net", "io", "ai", "cn", "co", "me", "app", "dev", "edu", "gov"})
_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\Z")
_HREF = re.compile(r'''(\s+href\s*=\s*)(?:"[^"]*"|'[^']*'|[^\s>]+)''', re.IGNORECASE)


def normalize_web_href(value: str) -> str:
    target = value.strip()
    protocol_relative = target.startswith("//")
    if not protocol_relative and (target.startswith(("/", ".", "#", "?")) or "/" not in target):
        return value
    candidate = "https:" + target if protocol_relative else "https://" + target
    try:
        parsed = urlsplit(candidate)
        host = parsed.hostname or ""
        labels = host.split(".")
        if (parsed.username is not None or parsed.password is not None
                or len(host) > 253 or len(labels) < 2 or labels[-1] not in _WEB_TLDS
                or any(not _LABEL.fullmatch(label) for label in labels)):
            return value
        if parsed.port is not None and not 1 <= parsed.port <= 65535:
            return value
    except ValueError:
        return value
    return candidate


class _AnchorNormalizer(HTMLParser):
    def __init__(self, source: str) -> None:
        super().__init__(convert_charrefs=False)
        self.offsets = [0, *(m.end() for m in re.finditer("\n", source))]
        self.edits: list[tuple[int, int, str]] = []
        self.code_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"pre", "code"}:
            self.code_depth += 1
        if tag != "a" or self.code_depth:
            return
        hrefs = [value for key, value in attrs if key == "href"]
        if len(hrefs) != 1 or hrefs[0] is None:
            return
        href = hrefs[0]
        normalized = normalize_web_href(href)
        if normalized == href:
            return
        raw = self.get_starttag_text() or ""
        replacement = _HREF.sub(
            lambda match: f'{match.group(1)}"{html.escape(normalized, quote=True)}"', raw, count=1,
        )
        line, column = self.getpos()
        start = self.offsets[line - 1] + column
        self.edits.append((start, start + len(raw), replacement))

    def handle_endtag(self, tag: str) -> None:
        if tag in {"pre", "code"}:
            self.code_depth = max(0, self.code_depth - 1)


def normalize_web_links_in_html(content: str) -> str:
    parser = _AnchorNormalizer(content)
    parser.feed(content)
    parser.close()
    if not parser.edits:
        return content
    parts: list[str] = []
    cursor = 0
    for start, end, replacement in parser.edits:
        parts.extend((content[cursor:start], replacement))
        cursor = end
    parts.append(content[cursor:])
    return "".join(parts)
