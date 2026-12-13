"""汇总同一导出事务的多次运行，向 CLI 和验收报告提供可核对的进度。"""
from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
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
