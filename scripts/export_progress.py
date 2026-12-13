"""汇总同一导出事务的多次运行，向 CLI 和验收报告提供可核对的进度。"""
from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path


@dataclass
class Totals:
    started: int
    attempts: int = 0
    body_requests: int = 0
    writes: int = 0
    resource_requests: int = 0
    downloaded_bytes: int = 0
    wait_seconds: int = 0
    rate_limits: int = 0
    rescans: int = 0
    interruptions: int = 0

    def __post_init__(self) -> None:
        if any(type(v) is not int or v < 0 for v in asdict(self).values()):
            raise ValueError("导出累计统计无效")


class ExportProgress:
    def __init__(
        self, root: Path, save: Callable[[Path, dict[str, object]], None],
    ) -> None:
        self.save = save
        self.path = root / "progress.json"
        self.baseline = root / "baseline-guids.json"
        self.started = self.last = time.monotonic()
        self.totals = (Totals(**json.loads(self.path.read_text(encoding="utf-8")))
                       if self.path.is_file() else Totals(int(time.time())))
        self.totals.attempts += 1
        self.persist()

    def persist(self) -> None:
        self.save(self.path, asdict(self.totals))

    @contextmanager
    def guard(self, state_file: Path, state: dict[str, object]) -> Iterator[None]:
        try:
            yield
        except Exception as exc:
            self.totals.interruptions += 1
            self.persist()
            self.save(state_file, {
                **state, "interruption": type(exc).__name__, "cumulative": asdict(self.totals),
            })
            raise

    def remember_baseline(self, identities: Iterable[str]) -> None:
        if not self.baseline.exists():
            self.save(self.baseline, {"guids": sorted(set(identities))})

    def display(self, stage: str, done: int, total: int) -> None:
        now = time.monotonic()
        if done == 1:
            self.started = now
        if done == total or done == 1 or now - self.last >= 60:
            eta = int((now - self.started) * (total - done) / max(1, done - 1))
            forecast = f"，按当前速度约剩 {eta} 秒" if 1 < done < total else ""
            print(f"{stage} {done}/{total}{forecast}", flush=True)
            self.last = now

    def summary(self, accepted: set[str], changed: set[str]) -> dict[str, int]:
        before = json.loads(self.baseline.read_text(encoding="utf-8"))["guids"]
        if not isinstance(before, list) or not all(isinstance(g, str) for g in before):
            raise ValueError("导出基线损坏")
        added = accepted.difference(before)
        updated = (accepted - added) & changed
        return {
            **asdict(self.totals),
            "elapsed_seconds": max(0, int(time.time()) - self.totals.started),
            "added": len(added),
            "updated": len(updated),
            "unchanged": len(accepted - added - updated),
        }


@dataclass(frozen=True)
class LocalStatus:
    job_id: str
    lock_present: bool
    pending: tuple[str, ...]
    verified_ranges: tuple[tuple[str, str], ...]
    processed: int
    candidates: int | None
    unreadable: int


def local_status(
    root: Path, task_id: str, selection: str, run: Path, report: Path,
    *, deduplication: str | None = None,
) -> LocalStatus:
    """只读扫描本地断点与同规则验收范围，不创建锁或打开目录数据库。"""
    pending: list[str] = []
    ranges: set[tuple[str, str]] = set()
    unreadable = 0

    def read(path: Path) -> dict[str, object]:
        nonlocal unreadable
        try:
            if not path.resolve().is_relative_to(root.resolve()):
                raise ValueError("状态目录越界")
            obj = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(obj, dict):
                raise TypeError("状态格式错误")
            return obj
        except (OSError, TypeError, ValueError):
            unreadable += 1
            return {}

    for path in (root / "transactions").glob("*/manifest.json"):
        if not re.fullmatch("[0-9a-f]{16}", path.parent.name):
            continue
        if read(path).get("state") in ("prepared", "in_progress"):
            pending.append(path.parent.name)
    reports = {p for p in (root / "reports").glob("*.json") if re.fullmatch("[0-9a-f]{16}", p.stem)}
    if report.is_file():
        reports.add(report)
    for path in reports:
        obj = read(path)
        job = obj.get("job")
        evidence = obj.get("selection")
        if (obj.get("ok") is not True or not isinstance(job, dict)
                or not isinstance(evidence, dict) or evidence.get("hash") != selection):
            continue
        try:
            if deduplication and evidence.get("deduplication") != deduplication:
                continue
            lower = date.fromisoformat(str(job.get("since")))
            upper = date.fromisoformat(str(job.get("until")))
            if lower >= upper:
                raise ValueError("空范围")
            ranges.add((lower.isoformat(), upper.isoformat()))
        except ValueError:
            unreadable += 1
    state = read(run) if run.is_file() else {}
    if state.get("job_id") != task_id or state.get("selection_hash") != selection:
        state = {}
    prior = state.get("processed")
    done = state.get("processed_count", len(prior) if isinstance(prior, dict) else 0)
    total = state.get("candidate_count")
    return LocalStatus(
        task_id, (root / "active-run.lock").exists(), tuple(sorted(pending)),
        tuple(sorted(ranges)), done if type(done) is int else 0,
        total if type(total) is int else None, unreadable,
    )
