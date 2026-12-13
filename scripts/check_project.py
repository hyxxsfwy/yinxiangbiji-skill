"""使用项目锁定环境执行分层静态检查和隔离回归，不访问真实账户或 Vault。"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STRICT_FILES = (
    "scripts/attachment_cache.py",
    "scripts/atomic_files.py",
    "scripts/check_project.py",
    "scripts/export_progress.py",
    "scripts/search_checkpoint.py",
    "scripts/material_review.py",
    "scripts/material_priority.py",
    "scripts/web_links.py",
    "tests/test_material_review.py",
    "tests/test_attachment_cache.py",
    "tests/test_incremental_export.py",
    "tests/test_read_retry.py",
    "tests/test_web_links.py",
)


def check(*args: str) -> None:
    start = time.monotonic()
    print("运行", *args, flush=True)
    env = dict(os.environ)
    env.update(
        PYTHONUTF8="1",
        PYTHONDONTWRITEBYTECODE="1",
        EVERNOTE_TOKEN="unit-test",
        EVERNOTE_NOTESTORE_URL="http://127.0.0.1:1/invalid",
        OBSIDIAN_VAULT_PATH=str(ROOT / "tests/.tmp-dummy-vault"),
        YINXIANG_SYNC_VAULT_PATH=str(ROOT / "tests/.tmp-dummy-sync"),
    )
    result = subprocess.run([sys.executable, "-m", *args], env=env, cwd=ROOT, check=False)
    print(f"{args[0]} 耗时 {time.monotonic() - start:.1f} 秒", flush=True)
    if result.returncode:
        raise SystemExit(result.returncode)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--quick", action="store_true", help="静态检查和新增导出回归")
    args = parser.parse_args()
    check("ruff", "check", "--select", "E9,F,B023", "scripts", "tests")
    check("ruff", "check", *STRICT_FILES)
    check("mypy")
    if args.quick:
        check("unittest", *(f"tests.{Path(p).stem}" for p in STRICT_FILES if p.startswith("tests/")))
    else:
        check("unittest", "discover", "-s", "tests", "-p", "test_*.py")


if __name__ == "__main__":
    main()
