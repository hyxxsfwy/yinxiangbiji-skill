"""保存关键词查询的已完成页，按笔记本范围和服务端同步序号校验重用。
只存筛选所需的元数据，分页结果交给导出器统一去重。
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class Candidate:
    guid: str
    title: str
    updated: int
    created: int
    notebookGuid: str

    def __post_init__(self) -> None:
        if not all(isinstance(value, str) and value for value in (self.guid, self.notebookGuid)):
            raise ValueError("无效的笔记或笔记本 ID")
        if not isinstance(self.title, str) or any(
            type(value) is not int or value <= 0 for value in (self.created, self.updated)
        ):
            raise ValueError("无效的标题或时间戳")


class NotePage(Protocol):
    @property
    def totalNotes(self) -> int: ...
    @property
    def notes(self) -> Iterable[Candidate] | None: ...


def _digest(data: object) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


class SearchPages:
    def __init__(
        self, root: Path, notebooks: Iterable[str], revision: int | None,
        save: Callable[[Path, dict[str, object]], None],
    ) -> None:
        if revision is not None and (type(revision) is not int or revision < 0):
            raise ValueError("同步序号无效")
        self.root = root
        self.scope = _digest([sorted(notebooks), revision]) if revision is not None else None
        self.save = save
        self.reused = 0
        self.fetched = 0

    def _load(self, path: Path, key: str) -> tuple[int, list[Candidate]] | None:
        if not self.scope or not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.pop("sha256", "") != _digest(data):
                return None
            if data["key"] != key or type(data["total"]) is not int:
                return None
            return data["total"], [Candidate(**row) for row in data["notes"]]
        except (KeyError, TypeError, ValueError):
            return None

    def collect(
        self, query: str, fetch: Callable[[int, int], NotePage],
    ) -> tuple[list[Candidate], int]:
        result: list[Candidate] = []
        seen: set[str] = set()
        total = None
        while total is None or len(result) < total:
            offset = len(result)
            limit = 250 if total is None else min(250, total - offset)
            path = self.root / f"page-{_digest(query)[:24]}-{offset}.json"
            if path.is_symlink() or not path.resolve().is_relative_to(self.root.resolve()):
                raise ValueError("非法分页断点路径")
            key = _digest([self.scope, query, offset])
            cached = self._load(path, key)
            if cached is not None:
                count, notes = cached
                self.reused += 1
            else:
                page = fetch(offset, limit)
                self.fetched += 1
                count = page.totalNotes
                notes = [
                    Candidate(n.guid, n.title or "", n.updated, n.created, n.notebookGuid)
                    for n in (page.notes or [])
                ]
            if type(count) is not int or count < 0 or (total is not None and count != total):
                raise RuntimeError("检索总数在分页中变化，请按同一任务续跑")
            total = count
            ids = {n.guid for n in notes}
            if (len(notes) > limit or offset + len(notes) > total or
                    (not notes and offset < total) or seen & ids or len(ids) != len(notes)):
                raise RuntimeError("分页存在重复、缺失或越界的笔记，拒绝验收")
            if cached is None and self.scope:
                data: dict[str, object] = {
                    "key": key, "total": total, "notes": [asdict(n) for n in notes],
                }
                self.save(path, {**data, "sha256": _digest(data)})
            seen.update(ids)
            result.extend(notes)
        return result, total
