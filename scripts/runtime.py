#!/usr/bin/env python3
"""印象笔记脚本共享的配置、控制台和 NoteStore 客户端工具。"""

from functools import wraps
from http.client import HTTPException
import os
from struct import error as StructError
from ssl import SSLEOFError
from pathlib import Path
import sys
import time

import evernote.edam.notestore.NoteStore as NoteStore
from evernote.edam.error.ttypes import EDAMErrorCode, EDAMSystemException
import thrift.protocol.TBinaryProtocol as TBinaryProtocol
import thrift.transport.THttpClient as THttpClient
from thrift.transport.TTransport import TTransportException


SKILL_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_HTTP_TIMEOUT_MS = 60_000


class RateLimitBudgetExceeded(RuntimeError):
    """服务端限流需要的等待时间超过当前任务预算。"""

    def __init__(self, required_seconds, waited_seconds=0):
        self.required_seconds = required_seconds
        self.waited_seconds = waited_seconds
        super().__init__(
            "印象笔记 API 限流，仍需等待 "
            f"{required_seconds} 秒；本任务已等待 {waited_seconds} 秒"
        )


def _read_dotenv(env_path):
    values = {}
    if not env_path.exists():
        return values

    with env_path.open("r", encoding="utf-8") as env_file:
        for raw_line in env_file:
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    return values


def load_config(env_path=None):
    """读取环境变量或 skill 根目录 .env，环境变量优先。"""
    path = Path(env_path) if env_path is not None else SKILL_ROOT / ".env"
    file_values = _read_dotenv(path)
    return (
        os.environ.get("EVERNOTE_TOKEN")
        or file_values.get("EVERNOTE_TOKEN"),
        os.environ.get("EVERNOTE_NOTESTORE_URL")
        or file_values.get("EVERNOTE_NOTESTORE_URL"),
    )


def load_setting(name, env_path=None):
    """读取任意环境配置项，环境变量优先于仓库根目录 .env。"""
    path = Path(env_path) if env_path is not None else SKILL_ROOT / ".env"
    if name in os.environ:
        return os.environ[name]
    return _read_dotenv(path).get(name)


def load_vault_root(explicit: str | Path | None = None, env_path: str | Path | None = None) -> Path:
    raw = explicit or load_setting("OBSIDIAN_VAULT_PATH", env_path)
    if not raw:
        raise ValueError("未配置 OBSIDIAN_VAULT_PATH")
    root = Path(raw).expanduser().resolve()
    if not root.is_dir() or not (root / ".obsidian").is_dir():
        raise ValueError(f"不是有效的 Obsidian Vault 根目录: {root}")
    if root.name in {
        "01_收集箱",
        "10_项目",
        "20_知识笔记",
        "30_精选资料",
        "80_系统",
        "90_归档",
        "99_废纸篓",
    }:
        raise ValueError("OBSIDIAN_VAULT_PATH 必须指向 Vault 根目录")
    return root


def configure_utf8_output() -> None:
    """确保包含中文和 emoji 的命令输出在 Windows 上使用 UTF-8。"""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")


class _CheckedTransport(THttpClient.THttpClient):
    def readAll(self, size: int) -> bytes:
        # 部分 Thrift 版本直接返回短读，导致解析器接受残缺附件或在下一字段报错。
        data = self.read(size)
        if len(data) != size:
            raise EOFError("NoteStore 响应不完整")
        return data


_READ_METHODS = (
    "findNotesMetadata", "listNotebooks", "listTags", "getNote",
    "getResourceData", "getSyncState", "getNoteContent",
)


def _retry_read(method, reconnect):
    @wraps(method)
    def read(*args, **kwargs):
        for attempt in range(5):
            try:
                return method(*args, **kwargs)
            except (TimeoutError, ConnectionError, EOFError, SSLEOFError, StructError,
                    HTTPException, TTransportException) as exc:
                if attempt == 4:
                    raise
                delay = 2 ** attempt
                print(
                    f"只读请求 {method.__name__} 遇到 {type(exc).__name__}，"
                    f"{delay} 秒后重试（{attempt + 1}/4）",
                    file=sys.stderr, flush=True,
                )
                time.sleep(delay)
                reconnect()
    return read


def create_note_store(
    note_store_url,
    token=None,
    request_timeout_ms=DEFAULT_HTTP_TIMEOUT_MS,
):
    """构造 NoteStore 客户端，不输出或持久化凭据。"""
    if not note_store_url:
        raise ValueError("未配置 EVERNOTE_NOTESTORE_URL")

    def protocol():
        transport = _CheckedTransport(note_store_url)
        transport.setTimeout(request_timeout_ms)
        if token:
            transport.setCustomHeaders({"Authorization": f"Bearer {token}"})
        return TBinaryProtocol.TBinaryProtocol(transport)

    client = NoteStore.Client(protocol())

    def reconnect():
        if client._iprot.trans.isOpen():
            client._iprot.trans.close()
        client._iprot = client._oprot = protocol()

    # 约束: 只重试明确列出的读取方法，账户写入失败时不得隐式重放。
    for name in _READ_METHODS:
        setattr(client, name, _retry_read(getattr(client, name), reconnect))
    return client


def find_notes_metadata(
    note_store,
    token,
    note_filter,
    max_results,
    result_spec,
    page_size=250,
):
    """分页拉取最多 ``max_results`` 条元数据，并返回总命中数。"""
    if max_results <= 0:
        return [], 0

    notes = []
    offset = 0
    total_notes = 0
    while len(notes) < max_results:
        limit = min(page_size, max_results - len(notes))
        result = note_store.findNotesMetadata(
            token,
            note_filter,
            offset,
            limit,
            result_spec,
        )
        total_notes = result.totalNotes
        page = list(result.notes or [])
        if not page:
            break
        notes.extend(page)
        offset += len(page)
        if offset >= total_notes:
            break
    return notes, total_notes


def find_all_notes_metadata(
    note_store,
    token,
    note_filter,
    result_spec,
    page_size=250,
):
    """分页读取服务端报告的全部元数据，禁止静默截断。"""
    if page_size <= 0:
        raise ValueError("page_size 必须大于 0")

    notes = []
    offset = 0
    total_notes = None
    while total_notes is None or offset < total_notes:
        limit = (
            page_size
            if total_notes is None
            else min(page_size, total_notes - offset)
        )
        result = note_store.findNotesMetadata(
            token,
            note_filter,
            offset,
            limit,
            result_spec,
        )
        total_notes = int(result.totalNotes or 0)
        page = list(result.notes or [])
        if not page:
            if offset < total_notes:
                raise RuntimeError(
                    "印象笔记元数据分页提前返回空页："
                    f"已读取 {offset}，服务端报告 {total_notes}"
                )
            break
        notes.extend(page)
        offset += len(page)

    if len(notes) != total_notes:
        raise RuntimeError(
            "印象笔记元数据未完整拉取："
            f"实际 {len(notes)}，服务端报告 {total_notes}"
        )
    return notes, total_notes


def call_with_rate_limit_retry(
    operation,
    *,
    mode="wait",
    max_wait_seconds=3600,
    sleep=time.sleep,
    on_wait=None,
):
    """按服务端建议等待时间重试限流操作，并限制累计等待预算。"""
    if mode not in {"wait", "stop"}:
        raise ValueError("mode 只能是 wait 或 stop")
    if max_wait_seconds < 0:
        raise ValueError("max_wait_seconds 不能小于 0")

    waited_seconds = 0
    while True:
        try:
            return operation()
        except EDAMSystemException as exc:
            if exc.errorCode != EDAMErrorCode.RATE_LIMIT_REACHED:
                raise
            required_seconds = max(0, int(exc.rateLimitDuration or 0))
            if (
                mode == "stop"
                or waited_seconds + required_seconds > max_wait_seconds
            ):
                raise RateLimitBudgetExceeded(
                    required_seconds=required_seconds,
                    waited_seconds=waited_seconds,
                ) from exc
            if on_wait is not None:
                on_wait(required_seconds)
            sleep(required_seconds)
            waited_seconds += required_seconds
