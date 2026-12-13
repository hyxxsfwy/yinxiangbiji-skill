"""为导出资料和索引提供同目录原子替换，兼容同步盘短暂文件锁。"""
from __future__ import annotations

import time
from pathlib import Path
from uuid import uuid4

REPLACE_ATTEMPTS = 241


def replace_with_retry(source: Path, destination: Path) -> None:
    for attempt in range(REPLACE_ATTEMPTS):
        try:
            source.replace(destination)
            return
        except PermissionError:
            if attempt + 1 == REPLACE_ATTEMPTS:
                raise
            time.sleep(0.25)


def publish_text(path: Path, content: str) -> None:
    temporary = path.with_name(f".export-{uuid4().hex}.tmp")
    try:
        temporary.write_text(content, encoding="utf-8", newline="\n")
        replace_with_retry(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
