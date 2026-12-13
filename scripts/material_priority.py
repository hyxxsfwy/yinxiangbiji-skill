"""根据去除属性和受控链接的资料正文，给出可解释的阅读建议。"""
import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

METHODS = re.compile(r"教程|指南|方法论|实战|实践|框架|步骤|原理|复盘|流程|手册|踩坑|案例|避坑|验证|局限")
NEWS = re.compile(r"刚刚|突发|重磅|官宣|首发|今日|快讯|本周|发布|上线|周报|日报|降价|涨价|最新版")
PROMO = re.compile(r"限时抢购|扫码报名|入群福利|最后[一二三\d]+天|早鸟价|限时特惠|立即购买")
LINE_TITLE = re.compile(r"(?m)^#\s+(.+)$")


@dataclass(frozen=True)
class Review:
    path: str
    action: str
    size: int
    evidence: tuple[str, ...]
    text_hash: str | None


def review(path: str, markdown: str) -> Review:
    body = markdown
    heading = LINE_TITLE.search(body)
    title = heading[1] if heading else Path(path).stem
    body = LINE_TITLE.sub("", body, count=1)
    body = re.sub(r"(?m)^(原文链接|来源链接).*$|!\[.*?\]\(.*?\)|https?://\S+", "", body)
    text = re.sub(r"\s+", "", body)
    size = len(text)
    digest = hashlib.sha256(text.encode()).hexdigest() if size >= 120 else None
    if size < 120:
        return Review(path, "查原文或附件", size, ("可检索正文不足120字符",), digest)
    news = NEWS.findall(title)
    methods = tuple(dict.fromkeys(METHODS.findall(title + "\n" + body)))
    promo = PROMO.findall(title + "\n" + body[:300])
    if promo:
        action, evidence = "核对推广内容", tuple(promo)
    elif news:
        action, evidence = "核对时效", tuple(news)
    elif size >= 600 and (METHODS.search(title) or len(methods) >= 3):
        action, evidence = "优先提炼", methods
    else:
        action, evidence = "按需查阅", methods or ("未命中优先规则",)
    return Review(path, action, size, evidence, digest)
