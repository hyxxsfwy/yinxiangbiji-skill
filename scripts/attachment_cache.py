"""按印象笔记资源标识复用已核验的 Vault 附件，向导出器提供完整资源。
SQLite 只保存相对路径和 SHA-256，缺失时才读取服务端数据。
"""
from __future__ import annotations

import hashlib
import re
import shutil
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


class ResourceData(Protocol):
    body: bytes | None
    bodyHash: bytes | str
    size: int


class Resource(Protocol):
    guid: str
    data: ResourceData


class SourceNote(Protocol):
    guid: str
    updated: int
    content: str
    resources: list[Resource] | None


@dataclass
class AttachmentStats:
    reused: int = 0
    downloaded: int = 0
    requests: int = 0
    downloaded_bytes: int = 0


def _key(resource: Resource) -> str:
    value = resource.data.bodyHash
    key = value.hex() if isinstance(value, bytes) else str(value).lower()
    if not re.fullmatch("[0-9a-f]{32}", key):
        raise ValueError("资源缺少有效的 Evernote bodyHash")
    return key


class AttachmentCache:
    def __init__(self, vault: Path, connection: sqlite3.Connection) -> None:
        self.vault = vault.resolve()
        self.connection = connection
        self.stats = AttachmentStats()
        connection.execute("""
            CREATE TABLE IF NOT EXISTS attachment_cache (
                resource_hash TEXT PRIMARY KEY, relative_path TEXT NOT NULL,
                sha256 TEXT NOT NULL, size INTEGER NOT NULL
            )
        """)

    def _read(self, key: str) -> bytes | None:
        row = self.connection.execute(
            "SELECT relative_path,sha256,size FROM attachment_cache WHERE resource_hash=?",
            (key,),
        ).fetchone()
        if not row:
            return None
        relative, digest, size = row
        path = (self.vault / relative).resolve()
        if (not path.is_relative_to(self.vault / "30_精选资料")
                or path.parent.name != "_attachments"
                or not path.is_file() or path.stat().st_size != size):
            return None
        body = path.read_bytes()
        return body if hashlib.sha256(body).hexdigest() == digest else None

    def remember(self, key: str, path: Path, digest: str) -> None:
        relative = path.resolve().relative_to(self.vault).as_posix()
        self.connection.execute(
            "INSERT OR REPLACE INTO attachment_cache VALUES (?,?,?,?)",
            (key, relative, digest, path.stat().st_size),
        )

    def hydrate(
        self, note: SourceNote, read_one: Callable[[str], bytes],
        read_all: Callable[[], SourceNote],
    ) -> None:
        resources = note.resources or []
        requested = set(re.findall(
            r"""<en-media\b[^>]*?\bhash=["']([0-9a-f]{32})["']""",
            note.content or "", re.IGNORECASE,
        ))
        by_key = {_key(r): r for r in resources}
        if any(k.lower() not in by_key for k in requested):
            raise ValueError("正文引用的资源缺少服务端元数据")
        bodies: dict[str, bytes] = {}
        missing = []
        for key, resource in by_key.items():
            body = resource.data.body or self._read(key)
            if body:
                bodies[key] = body
                self.stats.reused += 1
            else:
                missing.append(key)
        needed = sum(max(0, by_key[k].data.size or 0) for k in missing)
        if needed > shutil.disk_usage(self.vault).free:
            raise OSError(f"附件剩余空间不足，待下载 {needed} 字节")
        # 少量共享图片不应导致其余附件逐项请求；缓存大于缺项时优先节省流量。
        cached_bytes = sum(len(body) for body in bodies.values())
        downloaded_bytes = 0
        if len(missing) > 1 and cached_bytes <= needed:
            self.stats.requests += 1
            full = read_all()
            if full.guid != note.guid or full.updated != note.updated:
                raise RuntimeError("附件下载期间笔记版本已变化，请续跑")
            for resource in full.resources or []:
                if resource.data.body:
                    downloaded_bytes += len(resource.data.body)
                    key = _key(resource)
                    if key in missing:
                        bodies[key] = resource.data.body
        else:
            for key in missing:
                self.stats.requests += 1
                bodies[key] = read_one(by_key[key].guid)
                downloaded_bytes += len(bodies[key])
        for resource in resources:
            body = bodies.get(_key(resource))
            size = getattr(resource.data, "size", None)
            if not isinstance(body, bytes) or not body or (size is not None and len(body) != size):
                raise ValueError("附件为空或长度与服务端不一致")
            resource.data.body = body
        self.stats.downloaded += len(missing)
        self.stats.downloaded_bytes += downloaded_bytes
