#!/usr/bin/env python3
"""一次任务完成印象笔记多领域搜索、审核、导出和验收。"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime, time, timedelta
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time as time_module
import uuid

import evernote.edam.notestore.NoteStore as NoteStore
from evernote.edam.type.ttypes import NoteSortOrder

try:
    from .export_progress import ExportProgress
    from .attachment_cache import AttachmentCache
    from .search_checkpoint import SearchPages
    from .export_catalog import (
        CatalogEntry,
        ExportCatalog,
        KeywordCatalogEntry,
    )
    from .export_integrity import (
        scan_export_integrity,
        scan_keyword_export_integrity,
    )
    from .export_search_results import (
        DOMAIN_PROFILES,
        _CONTROLLED_LINKS_SECTION,
        _score_domain,
        assess_primary_domain,
        build_keyword_queries,
        domain_policy_hash,
        export_note_to_obsidian,
        full_body_text,
        markdown_attachments_complete,
    )
    from .export_snapshot import (
        prune_legacy_export_snapshots,
    )
    from .export_transaction import (
        VaultMutationJournal,
        prune_committed_transactions,
    )
    from .knowledge_base import (
        INDEX_FILENAME,
        _split_frontmatter,
        archived_freshness_key,
        archived_title_owners,
        extract_note_metadata,
        finalize_knowledge_base,
    )
    from .keyword_selection import (
        MANAGED_DOMAINS,
        assess_keyword_union,
        expanded_query_terms,
        keyword_selection_hash,
    )
    from .runtime import (
        RateLimitBudgetExceeded,
        call_with_rate_limit_retry,
        configure_utf8_output,
        create_note_store,
        find_all_notes_metadata,
        load_config,
        load_vault_root,
    )
    from .vault_state import (
        VaultStatePaths,
        migrate_legacy_state,
        require_path_within_vault,
        runtime_write_lock,
    )
    from .vault_git import (
        commit_transaction,
        preflight_vault_git,
    )
except ImportError:
    from export_progress import ExportProgress
    from attachment_cache import AttachmentCache
    from search_checkpoint import SearchPages
    from export_catalog import (
        CatalogEntry,
        ExportCatalog,
        KeywordCatalogEntry,
    )
    from export_integrity import (
        scan_export_integrity,
        scan_keyword_export_integrity,
    )
    from export_search_results import (
        DOMAIN_PROFILES,
        _CONTROLLED_LINKS_SECTION,
        _score_domain,
        assess_primary_domain,
        build_keyword_queries,
        domain_policy_hash,
        export_note_to_obsidian,
        full_body_text,
        markdown_attachments_complete,
    )
    from export_snapshot import (
        prune_legacy_export_snapshots,
    )
    from export_transaction import (
        VaultMutationJournal,
        prune_committed_transactions,
    )
    from knowledge_base import (
        INDEX_FILENAME,
        _split_frontmatter,
        archived_freshness_key,
        archived_title_owners,
        extract_note_metadata,
        finalize_knowledge_base,
    )
    from keyword_selection import (
        MANAGED_DOMAINS,
        assess_keyword_union,
        expanded_query_terms,
        keyword_selection_hash,
    )
    from runtime import (
        RateLimitBudgetExceeded,
        call_with_rate_limit_retry,
        configure_utf8_output,
        create_note_store,
        find_all_notes_metadata,
        load_config,
        load_vault_root,
    )
    from vault_state import (
        VaultStatePaths,
        migrate_legacy_state,
        require_path_within_vault,
        runtime_write_lock,
    )
    from vault_git import (
        commit_transaction,
        preflight_vault_git,
    )


REPO_ROOT = Path(__file__).resolve().parent.parent
_INVALID_DOMAIN_CHARACTER_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{index}" for index in range(1, 10)),
    *(f"LPT{index}" for index in range(1, 10)),
}
_ATOMIC_REPLACE_ATTEMPTS = 241
_ATOMIC_REPLACE_RETRY_SECONDS = 0.25


@dataclass(frozen=True)
class ExportJob:
    since: date
    until: date
    vault: Path
    domains: dict[str, tuple[str, ...]]
    selection_mode: str = "domain_gate"
    aliases: dict[str, tuple[str, ...]] = field(default_factory=dict)

    def target_for(self, domain):
        allowed_domains = set(self.domains)
        if self.selection_mode == "keyword_union":
            allowed_domains.update(MANAGED_DOMAINS)
        if domain not in allowed_domains:
            raise ValueError(f"任务未声明领域: {domain}")
        root = (self.vault / "30_精选资料").resolve()
        target = (root / domain).resolve()
        try:
            target.relative_to(root)
        except ValueError as exc:
            raise ValueError(f"领域目标逃逸出 30_精选资料: {domain}") from exc
        return target


def _parse_job_date(value, field):
    try:
        return date.fromisoformat(str(value))
    except ValueError as exc:
        raise ValueError(f"{field} 必须是 YYYY-MM-DD") from exc


def _valid_domain_name(domain):
    if (
        not domain
        or domain in {".", ".."}
        or domain[0] in {".", " "}
        or domain[-1] in {".", " "}
        or _INVALID_DOMAIN_CHARACTER_RE.search(domain)
    ):
        return False
    stem = domain.split(".", 1)[0].upper()
    return stem not in _WINDOWS_RESERVED_NAMES


def normalize_job(payload, vault):
    if not isinstance(payload, dict):
        raise ValueError("任务文件根节点必须是对象")
    since = _parse_job_date(payload.get("since"), "since")
    until = _parse_job_date(payload.get("until"), "until")
    if until <= since:
        raise ValueError("until 必须晚于 since")

    vault = Path(vault).expanduser().resolve()
    if vault.name == "30_精选资料":
        raise ValueError("vault 必须指向 Obsidian 根目录，不能指向 30_精选资料")
    if not vault.is_dir():
        raise ValueError(f"Obsidian vault 不存在: {vault}")

    selection_mode = str(
        payload.get("selection_mode", "domain_gate")
    ).strip()
    if selection_mode not in {"domain_gate", "keyword_union"}:
        raise ValueError(
            "selection_mode 只能是 domain_gate 或 keyword_union"
        )

    raw_domains = payload.get("domains")
    if not isinstance(raw_domains, dict) or not raw_domains:
        raise ValueError("domains 必须是非空对象")
    domains = {}
    for domain, settings in raw_domains.items():
        if not isinstance(domain, str) or not _valid_domain_name(domain):
            raise ValueError(f"领域名称无效: {domain!r}")
        if selection_mode == "domain_gate" and domain not in DOMAIN_PROFILES:
            raise ValueError(f"不支持的领域: {domain}")
        if not isinstance(settings, dict):
            raise ValueError(f"{domain}.keywords 配置无效")
        raw_keywords = settings.get("keywords")
        if not isinstance(raw_keywords, list):
            raise ValueError(f"{domain}.keywords 必须是数组")
        keywords = tuple(
            dict.fromkeys(
                str(keyword).strip()
                for keyword in raw_keywords
                if str(keyword).strip()
            )
        )
        if not keywords:
            raise ValueError(f"{domain}.keywords 不能为空")
        domains[domain] = keywords

    canonical_keywords = {
        keyword
        for keywords in domains.values()
        for keyword in keywords
    }
    raw_aliases = payload.get("aliases", {})
    if not isinstance(raw_aliases, dict):
        raise ValueError("aliases 必须是对象")
    aliases = {}
    for canonical_keyword, raw_terms in raw_aliases.items():
        if canonical_keyword not in canonical_keywords:
            raise ValueError(f"别名键不是规范关键词: {canonical_keyword}")
        if not isinstance(raw_terms, list) or not raw_terms:
            raise ValueError(f"{canonical_keyword} 的别名必须是非空字符串数组")
        terms = []
        for raw_term in raw_terms:
            if not isinstance(raw_term, str) or not raw_term.strip():
                raise ValueError(
                    f"{canonical_keyword} 的别名必须是非空字符串数组"
                )
            terms.append(raw_term.strip())
        aliases[canonical_keyword] = tuple(dict.fromkeys(terms))

    return ExportJob(
        since=since,
        until=until,
        vault=vault,
        domains=domains,
        selection_mode=selection_mode,
        aliases=aliases,
    )


def _read_job_payload(path):
    path = Path(path)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"无法读取任务文件 {path}: {exc}") from exc


def _job_from_payload(payload, vault):
    if isinstance(payload, dict) and "vault" in payload:
        print(
            "警告：任务文件中的 vault 字段已废弃，"
            "使用 OBSIDIAN_VAULT_PATH"
        )
    return normalize_job(payload, vault)


def load_job(path, vault):
    return _job_from_payload(_read_job_payload(path), vault)


def _job_id(job):
    if job.selection_mode != "keyword_union":
        return _v2_job_id(job)
    # 领域顺序参与并列判定。兼容相同选择指纹的旧版未完成事务。
    selection = keyword_selection_hash(job.domains, job.aliases)
    old = _v2_job_id(job)
    manifest = VaultStatePaths.for_vault(job.vault).root / "transactions" / old / "manifest.json"
    if manifest.is_file():
        checkpoint = json.loads(manifest.read_text(encoding="utf-8"))
        if (checkpoint.get("state") in {"prepared", "in_progress"}
                and checkpoint.get("selection_hash") == selection):
            return old
    return hashlib.sha256(f"3:{old}:{selection}".encode()).hexdigest()[:16]


def _v2_job_id(job):
    payload = {
        "version": 2,
        "since": job.since.isoformat(),
        "until": job.until.isoformat(),
        "domains": {
            domain: list(keywords)
            for domain, keywords in sorted(job.domains.items())
        },
    }
    if job.selection_mode != "domain_gate" or job.aliases:
        payload["selection_mode"] = job.selection_mode
        payload["aliases"] = {
            canonical_keyword: list(terms)
            for canonical_keyword, terms in sorted(job.aliases.items())
        }
    return hashlib.sha256(
        json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()[:16]


def _legacy_job_id(job, vault):
    payload = {
        "since": job.since.isoformat(),
        "until": job.until.isoformat(),
        "vault": str(Path(vault).expanduser().resolve()).casefold(),
        "domains": {
            domain: list(keywords)
            for domain, keywords in sorted(job.domains.items())
        },
    }
    return hashlib.sha256(
        json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()[:16]


def _files_have_same_content(first, second):
    first = Path(first)
    second = Path(second)
    if first.stat().st_size != second.stat().st_size:
        return False
    with first.open("rb") as first_file, second.open("rb") as second_file:
        while True:
            first_chunk = first_file.read(1024 * 1024)
            second_chunk = second_file.read(1024 * 1024)
            if first_chunk != second_chunk:
                return False
            if not first_chunk:
                return True


def _require_compatible_target(source, target, concurrent=False):
    target = Path(target)
    if not target.exists():
        return
    if (
        not target.is_file()
        or not _files_have_same_content(source, target)
    ):
        qualifier = "并发创建的" if concurrent else "已有"
        raise ValueError(
            f"v1 状态与{qualifier} v2 状态冲突，未覆盖: {target}"
        )


def _copy_without_overwrite(source, target):
    source = Path(source)
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    staged = target.parent / f".{target.name}.{uuid.uuid4().hex}.tmp"
    try:
        shutil.copyfile(source, staged)
        if target.exists():
            _require_compatible_target(staged, target)
            return None
        try:
            os.link(staged, target)
        except FileExistsError:
            _require_compatible_target(staged, target, concurrent=True)
            return None
        return staged.stat()
    finally:
        staged.unlink(missing_ok=True)


def _rollback_adopted_targets(published):
    for target, created_stat in reversed(published):
        quarantine = (
            target.parent / f".{target.name}.{uuid.uuid4().hex}.rollback"
        )
        try:
            os.replace(target, quarantine)
        except FileNotFoundError:
            continue

        current_stat = quarantine.stat()
        owned_by_batch = (
            current_stat.st_dev == created_stat.st_dev
            and current_stat.st_ino == created_stat.st_ino
        )
        if owned_by_batch:
            quarantine.unlink()
            continue

        try:
            os.link(quarantine, target)
        except FileExistsError as exc:
            raise ValueError(
                f"接管回滚时目标被再次占用，并发文件保留在 {quarantine}"
            ) from exc
        else:
            quarantine.unlink()


def _adopt_legacy_job_state(paths, job, payload):
    legacy_vault = payload.get("vault") if isinstance(payload, dict) else None
    if not isinstance(legacy_vault, str) or not legacy_vault.strip():
        return
    legacy_id = _legacy_job_id(job, legacy_vault)
    current_id = _job_id(job)
    candidates = tuple(
        (source, target)
        for source, target in (
            (
                paths.runs / f"multi-export-{legacy_id}.json",
                paths.runs / f"multi-export-{current_id}.json",
            ),
            (
                paths.reports / f"{legacy_id}.json",
                paths.reports / f"{current_id}.json",
            ),
        )
        if source.is_file()
    )
    for source, target in candidates:
        _require_compatible_target(source, target)
    published = []
    try:
        for source, target in candidates:
            created_stat = _copy_without_overwrite(source, target)
            if created_stat is not None:
                published.append((target, created_stat))
    except BaseException as original:
        try:
            _rollback_adopted_targets(published)
        except BaseException as rollback_error:
            original.add_note(
                f"旧任务接管回滚失败，原始异常仍为首要错误: "
                f"{rollback_error!r}"
            )
        raise


def _replace_path_with_retry(source, destination):
    for attempt in range(_ATOMIC_REPLACE_ATTEMPTS):
        try:
            Path(source).replace(destination)
            return
        except PermissionError:
            if attempt + 1 == _ATOMIC_REPLACE_ATTEMPTS:
                raise
            time_module.sleep(_ATOMIC_REPLACE_RETRY_SECONDS)


def _atomic_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(
            payload,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    _replace_path_with_retry(temporary, path)


def _catalog_path_is_current(job, entry, metadata):
    if not entry.canonical_path:
        return False
    candidate = (job.vault / Path(*Path(entry.canonical_path).parts)).resolve()
    try:
        candidate.relative_to(job.vault)
    except ValueError:
        return False
    if not markdown_attachments_complete(candidate):
        return False
    try:
        exported = extract_note_metadata(candidate)
    except (OSError, UnicodeError, ValueError):
        return False
    return (
        exported.guid == metadata.guid
        and int(exported.updated.timestamp())
        == int(metadata.updated / 1000)
        and candidate.parent.parent.name == entry.primary_domain
    )


def _content_analysis(content):
    body = full_body_text(content)
    scores = {}
    evidence = {}
    labels = []
    for domain, profile in DOMAIN_PROFILES.items():
        score, eligible, domain_evidence = _score_domain(body, profile)
        scores[domain] = score
        evidence[domain] = tuple(domain_evidence)
        if eligible:
            labels.append(domain)
    summary = body[:360].strip()
    if len(body) > 360:
        summary = summary.rstrip("，,；;。 ") + "……"
    return body, scores, evidence, tuple(labels), summary


def _known_vault_domains(job):
    existing_root = job.vault / "30_精选资料"
    existing = []
    if existing_root.is_dir():
        vault_root = job.vault.resolve()
        selected_root = existing_root.resolve()
        try:
            selected_root.relative_to(vault_root)
        except ValueError as exc:
            raise ValueError(
                f"精选资料目录逃逸出 Vault: {existing_root}"
            ) from exc
        for path in sorted(existing_root.iterdir(), key=lambda item: item.name):
            if not path.is_dir() or not _valid_domain_name(path.name):
                continue
            try:
                path.resolve().relative_to(selected_root)
            except ValueError as exc:
                raise ValueError(
                    f"领域目录逃逸出 30_精选资料: {path.name}"
                ) from exc
            existing.append(path.name)
    return tuple(dict.fromkeys((*job.domains, *existing)))


def bootstrap_catalog_from_vault(job, catalog, policy_hash, seen_at):
    """用现有规范 Markdown 初始化跨任务目录，避免再次请求历史正文。"""
    bootstrapped = 0
    for directory_domain in _known_vault_domains(job):
        root = job.vault / "30_精选资料" / directory_domain
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*.md")):
            if path.name == INDEX_FILENAME:
                continue
            try:
                markdown = path.read_text(encoding="utf-8")
                fields, body_lines = _split_frontmatter(markdown)
                metadata = extract_note_metadata(path)
            except (OSError, UnicodeError, ValueError):
                continue
            if (
                fields.get("type") != "资料"
                or fields.get("domain") != directory_domain
            ):
                continue
            try:
                updated_ms = int(fields["source_updated_ms"])
            except (KeyError, TypeError, ValueError):
                updated_ms = int(metadata.updated.timestamp() * 1000)
            if catalog.get_current(
                metadata.guid,
                updated_ms,
                policy_hash,
            ) is not None:
                continue
            body_markdown = "\n".join(body_lines)
            assessment = assess_primary_domain(
                title=metadata.title,
                content=body_markdown,
                allowed_domains=tuple(DOMAIN_PROFILES),
            )
            if (
                not assessment.matched
                or assessment.domain != directory_domain
                or not markdown_attachments_complete(path)
            ):
                continue
            body, scores, evidence, labels, summary = _content_analysis(
                body_markdown
            )
            fetched_at = datetime.fromtimestamp(
                path.stat().st_mtime
            ).astimezone().isoformat(timespec="seconds")
            catalog.upsert(
                CatalogEntry(
                    guid=metadata.guid,
                    updated_ms=updated_ms,
                    title=metadata.title,
                    created_ms=int(metadata.created.timestamp() * 1000),
                    notebook_name=fields.get("notebook", "未知笔记本"),
                    summary=summary,
                    body_sha256=hashlib.sha256(
                        body.encode("utf-8")
                    ).hexdigest(),
                    policy_hash=policy_hash,
                    outcome="accepted",
                    primary_domain=directory_domain,
                    domain_labels=labels,
                    scores=scores,
                    evidence=evidence,
                    canonical_path=path.relative_to(job.vault).as_posix(),
                    first_fetched_at=fetched_at,
                    last_fetched_at=fetched_at,
                    last_seen_at=seen_at,
                )
            )
            bootstrapped += 1
    return bootstrapped


def bootstrap_keyword_catalog_from_vault(
    job,
    catalog,
    selection_hash,
    seen_at,
    candidates=None,
):
    """从完整且匹配当前关键词任务的现有 Markdown 回填分析缓存。"""
    bootstrapped = 0
    for directory_domain in dict.fromkeys((*job.domains, *MANAGED_DOMAINS)):
        root = job.target_for(directory_domain)
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*.md")):
            if path.name == INDEX_FILENAME:
                continue
            try:
                markdown = path.read_text(encoding="utf-8")
                fields, body_lines = _split_frontmatter(markdown)
                metadata = extract_note_metadata(path)
                updated_ms = int(fields["source_updated_ms"])
                if candidates is not None and (metadata.guid not in candidates or
                        candidates[metadata.guid].updated != updated_ms):
                    continue
            except (KeyError, OSError, TypeError, UnicodeError, ValueError):
                continue
            if (
                fields.get("type") != "资料"
                or fields.get("domain") != directory_domain
                or not (
                    job.since
                    <= metadata.created.date()
                    < job.until
                )
                or not markdown_attachments_complete(path)
            ):
                continue
            if (
                catalog.get_keyword_current(
                    metadata.guid,
                    updated_ms,
                    selection_hash,
                )
                is not None
            ):
                continue

            body_markdown = _selection_body(body_lines)
            assessment = assess_keyword_union(
                metadata.title,
                body_markdown,
                job.domains,
                job.aliases,
            )
            if (
                not assessment.matched
                or assessment.primary_domain != directory_domain
            ):
                continue

            body = full_body_text(body_markdown)
            summary = body[:360].strip()
            if len(body) > 360:
                summary = summary.rstrip("，。；; ") + "……"
            fetched_at = datetime.fromtimestamp(
                path.stat().st_mtime
            ).astimezone().isoformat(timespec="seconds")
            catalog.upsert_keyword(
                KeywordCatalogEntry(
                    guid=metadata.guid,
                    updated_ms=updated_ms,
                    selection_hash=selection_hash,
                    title=metadata.title,
                    created_ms=int(metadata.created.timestamp() * 1000),
                    notebook_name=fields.get("notebook", "未知笔记本"),
                    summary=summary,
                    body_sha256=hashlib.sha256(
                        body.encode("utf-8")
                    ).hexdigest(),
                    outcome="accepted",
                    primary_domain=directory_domain,
                    matched_keywords=assessment.matched_keywords,
                    matched_terms=assessment.matched_terms,
                    canonical_path=path.relative_to(job.vault).as_posix(),
                    first_fetched_at=fetched_at,
                    last_fetched_at=fetched_at,
                    last_seen_at=seen_at,
                )
            )
            bootstrapped += 1
    return bootstrapped


def _updated_seconds(metadata):
    return int((getattr(metadata, "updated", 0) or 0) / 1000)


def _candidate_sort_key(metadata):
    return (
        getattr(metadata, "updated", 0) or 0,
        getattr(metadata, "created", 0) or 0,
        str(getattr(metadata, "guid", "") or ""),
    )


def _keyword_integrity_summary(integrity):
    issue_counts = Counter(
        issue.kind
        for domain in integrity.domains.values()
        for issue in domain.issues
    )
    return {
        "missing_attachments": issue_counts["missing_attachment"],
        "missing_index_targets": issue_counts["missing_index_target"],
        "index_missing_articles": issue_counts["index_missing_article"],
        "domain_duplicates": (
            issue_counts["duplicate_guid"]
            + issue_counts["duplicate_title"]
        ),
        "cross_domain_guid_duplicates": len(
            integrity.cross_domain_guid_duplicates
        ),
        "cross_domain_title_duplicates": len(
            integrity.cross_domain_title_duplicates
        ),
        "selection_hash_mismatches": issue_counts[
            "selection_hash_mismatch"
        ],
        "missing_keyword_cache": issue_counts["missing_keyword_cache"],
        "out_of_range_articles": issue_counts["out_of_range_article"],
    }


def _selection_body(body_lines):
    # 知识库追加的双链、附件名和链接地址不属于原始笔记正文。
    body = _CONTROLLED_LINKS_SECTION.sub("", "\n".join(body_lines))
    body = re.sub(r"!\[[^\]]*\]\([^\n]*?\)", "", body)
    return re.sub(r"\[([^\]]*)\]\([^\n]*?\)", r"\1", body)


def _refresh_local_selection(job, catalog, entry, metadata, journal):
    """对同版本、同目录的导出只刷新筛选字段，保留原文与双链。"""
    if not entry.canonical_path or not entry.primary_domain:
        return False
    path = (job.vault / entry.canonical_path).resolve()
    if (not path.is_relative_to(job.target_for(entry.primary_domain).resolve())
            or not markdown_attachments_complete(path)):
        return False
    original = path.read_bytes()
    text = original.decode("utf-8")
    fields, lines = _split_frontmatter(text)
    previous_hash = fields.get("selection_hash")
    if (not previous_hash or previous_hash == entry.selection_hash
            or fields.get("selection_mode") != "keyword_union"
            or fields.get("source") != "Evernote"
            or fields.get("source_guid") != metadata.guid
            or fields.get("source_updated_ms") != str(metadata.updated)
            or fields.get("domain") != entry.primary_domain
            or entry.title != metadata.title):
        return False
    previous = catalog.get_keyword_current(metadata.guid, metadata.updated, previous_hash)
    if (not previous or previous.outcome != "accepted"
            or previous.canonical_path != entry.canonical_path):
        return False
    assessment = assess_keyword_union(metadata.title, _selection_body(lines), job.domains, job.aliases)
    if (not assessment.matched or assessment.primary_domain != entry.primary_domain
            or assessment.matched_keywords != entry.matched_keywords):
        return False
    if not set(previous.matched_terms).intersection(assessment.matched_terms):
        if not assess_keyword_union(metadata.title, "", job.domains, job.aliases).matched:
            return False
    end = re.search(r"(?m)^---\r?$", text[3:])
    if not end:
        return False
    header, tail = text[:end.start() + 3], text[end.start() + 3:]
    for key, value in (("selection_hash", entry.selection_hash),
                       ("matched_keywords", entry.matched_keywords)):
        replacement = f"{key}: {json.dumps(value, ensure_ascii=False)}"
        header, count = re.subn(rf"(?m)^{key}:[^\r\n]*", lambda _: replacement, header)
        if count != 1:
            return False
    journal.prepare_write(path)
    if path.read_bytes() != original:
        raise RuntimeError(f"本地资料在重新筛选时发生变化: {path.name}")
    temporary = path.with_suffix(f".{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_bytes((header + tail).encode("utf-8"))
        _replace_path_with_retry(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    journal.record_write(path)
    return True


def _keyword_catalog_path_is_current(job, entry, metadata):
    if not entry.canonical_path or not entry.primary_domain:
        return False
    candidate = (
        job.vault / Path(*Path(entry.canonical_path).parts)
    ).resolve()
    try:
        candidate.relative_to(job.vault)
    except ValueError:
        return False
    if not markdown_attachments_complete(candidate):
        return False
    try:
        markdown = candidate.read_text(encoding="utf-8")
        fields, _body_lines = _split_frontmatter(markdown)
        exported = extract_note_metadata(candidate)
        exported_updated_ms = int(fields["source_updated_ms"])
    except (KeyError, OSError, TypeError, UnicodeError, ValueError):
        return False
    return (
        exported.guid == str(metadata.guid)
        and exported_updated_ms == int(metadata.updated)
        and fields.get("domain") == entry.primary_domain
        and fields.get("selection_mode") == "keyword_union"
        and fields.get("selection_hash") == entry.selection_hash
    )


def _metadata_freshness_key(metadata):
    return archived_freshness_key(
        datetime.fromtimestamp(int(metadata.updated) / 1000),
        datetime.fromtimestamp(int(metadata.created) / 1000),
        str(metadata.guid),
    )


def _historical_title_owner_is_fresher(
    owners_by_title,
    title,
    metadata,
):
    owner = owners_by_title.get(title.strip())
    if owner is None or owner.guid == str(metadata.guid):
        return False
    owner_key = archived_freshness_key(
        owner.updated,
        owner.created,
        owner.guid,
    )
    return owner_key > _metadata_freshness_key(metadata)


def _older_historical_title_paths(
    notes_by_title,
    title,
    metadata,
):
    candidate_key = _metadata_freshness_key(metadata)
    return tuple(
        note.path
        for note in notes_by_title.get(title.strip(), ())
        if archived_freshness_key(
            note.updated,
            note.created,
            note.guid,
        )
        < candidate_key
    )


def _keyword_summary_and_hash(content):
    body = full_body_text(content or "")
    summary = body[:360].strip()
    if len(body) > 360:
        summary = summary.rstrip("，。；; ") + "……"
    return (
        summary,
        hashlib.sha256(body.encode("utf-8")).hexdigest(),
    )


def _keyword_entry_from_note(
    *,
    note,
    metadata,
    notebook_name,
    selection_hash,
    assessment,
    outcome,
    canonical_path,
    first_fetched_at,
    now,
):
    summary, body_sha256 = _keyword_summary_and_hash(note.content or "")
    return KeywordCatalogEntry(
        guid=str(metadata.guid),
        updated_ms=int(metadata.updated),
        selection_hash=selection_hash,
        title=note.title,
        created_ms=int(metadata.created),
        notebook_name=notebook_name,
        summary=summary,
        body_sha256=body_sha256,
        outcome=outcome,
        primary_domain=assessment.primary_domain,
        matched_keywords=assessment.matched_keywords,
        matched_terms=assessment.matched_terms,
        canonical_path=canonical_path,
        first_fetched_at=first_fetched_at,
        last_fetched_at=now,
        last_seen_at=now,
    )


def reconcile_keyword_outputs(
    job,
    catalog,
    selection_hash,
    task_id,
    *,
    expected_candidates,
    older_title_paths=(),
    journal=None,
):
    """将当前关键词任务判定为非规范的旧副本移入可恢复隔离区。"""
    state_root = VaultStatePaths.for_vault(job.vault).root
    quarantine_root = state_root / "quarantine" / task_id
    manifest_path = quarantine_root / "manifest.json"
    records = []
    affected_domains = set()

    def quarantine_path(path, metadata, reason):
        source = Path(path).resolve()
        try:
            relative_path = source.relative_to(job.vault)
        except ValueError as exc:
            raise ValueError(
                f"隔离源文件逃逸出 Vault: {source}"
            ) from exc
        if (
            len(relative_path.parts) < 3
            or relative_path.parts[0] != "30_精选资料"
        ):
            raise ValueError(
                f"隔离源文件不在领域目录内: {source}"
            )
        if not source.is_file():
            return

        relative = relative_path.as_posix()
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        destination = (
            quarantine_root
            / "files"
            / relative_path
        )
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists():
            existing_digest = hashlib.sha256(
                destination.read_bytes()
            ).hexdigest()
            if existing_digest != digest:
                destination = destination.with_name(
                    f"{destination.stem}_{digest[:12]}"
                    f"{destination.suffix}"
                )
                if destination.exists():
                    version_digest = hashlib.sha256(
                        destination.read_bytes()
                    ).hexdigest()
                    if version_digest != digest:
                        raise RuntimeError(
                            "隔离区哈希文件冲突，未移动旧副本: "
                            f"{destination}"
                        )
                    if journal is not None:
                        journal.prepare_delete(source)
                    source.unlink()
                    if journal is not None:
                        journal.record_delete(source)
                else:
                    if journal is not None:
                        journal.prepare_move(source, destination)
                    _replace_path_with_retry(source, destination)
                    if journal is not None:
                        journal.record_move(source, destination)
            else:
                if journal is not None:
                    journal.prepare_delete(source)
                source.unlink()
                if journal is not None:
                    journal.record_delete(source)
        else:
            if journal is not None:
                journal.prepare_move(source, destination)
            _replace_path_with_retry(source, destination)
            if journal is not None:
                journal.record_move(source, destination)
        records.append(
            {
                "guid": metadata.guid,
                "reason": reason,
                "sha256": digest,
                "source": relative,
                "quarantine": destination.relative_to(
                    job.vault
                ).as_posix(),
            }
        )
        affected_domains.add(relative_path.parts[1])

    candidate_updates = {
        str(guid): int(updated_ms)
        for guid, updated_ms in expected_candidates.items()
    }
    for directory_domain in _known_vault_domains(job):
        root = job.vault / "30_精选资料" / directory_domain
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*.md")):
            if path.name == INDEX_FILENAME:
                continue
            try:
                fields, _body_lines = _split_frontmatter(
                    path.read_text(encoding="utf-8")
                )
                metadata = extract_note_metadata(path)
            except (OSError, TypeError, UnicodeError, ValueError):
                continue
            expected_updated_ms = candidate_updates.get(metadata.guid)
            if expected_updated_ms is None:
                continue
            if not (
                job.since <= metadata.created.date() < job.until
            ):
                continue

            entry = catalog.get_keyword_current(
                metadata.guid,
                expected_updated_ms,
                selection_hash,
            )
            if entry is None:
                continue
            relative = path.relative_to(job.vault).as_posix()
            if (
                entry.outcome == "accepted"
                and entry.canonical_path == relative
            ):
                continue

            if entry.outcome == "accepted":
                if not entry.canonical_path:
                    continue
                canonical = (
                    job.vault
                    / Path(*Path(entry.canonical_path).parts)
                ).resolve()
                try:
                    canonical.relative_to(job.vault)
                except ValueError:
                    continue
                if not markdown_attachments_complete(canonical):
                    continue
                reason = "noncanonical_path"
            elif entry.outcome in {"rejected", "duplicate_title"}:
                reason = entry.outcome
            else:
                continue

            quarantine_path(path, metadata, reason)

    for path in sorted(
        {Path(item).resolve() for item in older_title_paths},
        key=str,
    ):
        if not path.is_file():
            continue
        metadata = extract_note_metadata(path)
        # 同 GUID 原地更新后，历史标题路径可能已成为当前规范文件。
        updated = candidate_updates.get(metadata.guid)
        if updated is not None:
            current = catalog.get_keyword_current(metadata.guid, updated, selection_hash)
            if (current and current.outcome == "accepted"
                    and current.canonical_path == path.relative_to(job.vault).as_posix()):
                continue
        quarantine_path(
            path,
            metadata,
            "older_cross_domain_title",
        )

    previous_records = []
    if manifest_path.is_file():
        try:
            previous = json.loads(
                manifest_path.read_text(encoding="utf-8")
            )
            previous_records = list(previous.get("records", ()))
        except (OSError, TypeError, UnicodeError, ValueError):
            previous_records = []
    combined = {
        (
            item["source"],
            item.get("sha256") or item.get("quarantine", ""),
        ): item
        for item in (*previous_records, *records)
    }
    if records or not manifest_path.exists():
        if journal is not None:
            journal.prepare_write(manifest_path)
        _atomic_json(
            manifest_path,
            {
                "job_id": task_id,
                "selection_hash": selection_hash,
                "records": [
                    combined[key]
                    for key in sorted(combined)
                ],
            },
        )
        if journal is not None:
            journal.record_write(manifest_path)
    return {
        "quarantined": len(records),
        "quarantined_total": len(combined),
        "manifest": str(manifest_path),
        "affected_domains": sorted(affected_domains),
    }


def _open_keyword_transaction(job, task_id, selection_hash, catalog_path):
    paths = VaultStatePaths.for_vault(job.vault)
    root = paths.root
    catalog = Path(catalog_path).resolve()
    protected = catalog.is_relative_to(paths.root.resolve())
    if not protected:
        if (job.vault / ".git").is_dir():
            raise ValueError("启用 Vault Git 后，关键词目录库必须位于 Vault 的 .state 内")
        catalog = root / "external-catalog-not-protected.sqlite3"
    # 这里只估算已知的 SQLite 一致快照下限，附件所需空间在下载前另行检查。
    required = catalog.stat().st_size if protected and catalog.is_file() else 0
    if shutil.disk_usage(job.vault).free <= required:
        raise OSError(f"Vault 剩余空间不足以创建目录库快照，至少需要 {required} 字节")
    directory = root / "transactions" / task_id
    require_path_within_vault(directory, job.vault, "导出事务", allowed_root=root)
    manifest = directory / "manifest.json"
    if manifest.is_file():
        previous = json.loads(manifest.read_text(encoding="utf-8"))
        if previous.get("state") in {"committed", "rolled_back"}:
            # 同一任务再次增量执行必须建立新前像，不能覆写上轮回滚基线。
            preflight_vault_git(job.vault)
            directory.rename(directory.with_name(f"{task_id}-{uuid.uuid4().hex[:12]}"))
    if manifest.is_file():
        journal = VaultMutationJournal.begin(job.vault, root, task_id, selection_hash, catalog)
        if not (job.vault / ".git").is_dir():
            journal.verify_resume_state()
        baseline = preflight_vault_git(job.vault, journal=journal)
    else:
        baseline = preflight_vault_git(job.vault)
        journal = VaultMutationJournal.begin(
            job.vault, root, task_id, selection_hash, catalog, baseline_git_head=baseline.head,
        )
    return journal, baseline, protected


class _SourceChanged(RuntimeError):
    def __init__(self, waited):
        super().__init__("印象笔记在同步过程中仍有变化，已保留事务，请续跑")
        self.waited = waited


def _run_keyword_union_job(
    job,
    note_store,
    token,
    *,
    catalog_path,
    state_file,
    report_file,
    rate_limit_mode="wait",
    max_rate_limit_wait=3600,
    verbose=False,
    rescan=False,
):
    selection_hash = keyword_selection_hash(job.domains, job.aliases)
    wait_stats = {"events": 0, "seconds": 0}
    processed = {}
    search_stats = []
    candidates = {}
    counts = {
        "unique_guids": 0,
        "accepted": 0,
        "rejected": 0,
        "duplicate_titles": 0,
        "body_requests": 0,
    }
    cache_counts = {
        "hits": 0,
        "stale": 0,
        "bootstrapped": 0,
        "body_requests_saved": 0,
        "rows_for_candidates": 0,
        "local_reselected": 0,
    }
    materialization = {
        "written": 0,
        "already_exported": 0,
    }
    task_id = _job_id(job)
    progress = None
    state_payload = {
        "version": 2,
        "job_id": task_id,
        "selection_mode": "keyword_union",
        "selection_hash": selection_hash,
        "processed": processed,
    }

    def on_wait(seconds):
        wait_stats["events"] += 1
        wait_stats["seconds"] += seconds
        if progress is not None:
            progress.totals.wait_seconds += seconds
            progress.totals.rate_limits += 1
            progress.persist()
        print(
            f"API 限流，等待 {seconds} 秒后继续",
            flush=True,
        )

    def api_call(operation):
        remaining = max(0, max_rate_limit_wait - wait_stats["seconds"])
        return call_with_rate_limit_retry(
            operation,
            mode=rate_limit_mode,
            max_wait_seconds=remaining,
            on_wait=on_wait,
        )

    notebooks = api_call(lambda: note_store.listNotebooks(token))
    notebook_map = {item.guid: item.name for item in notebooks}
    state_root = VaultStatePaths.for_vault(job.vault).root
    journal, git_baseline, catalog_protected = _open_keyword_transaction(
        job, task_id, selection_hash, catalog_path
    )
    progress = ExportProgress(journal.transaction_dir, _atomic_json)
    progress.totals.rescans += int(rescan)
    progress.totals.wait_seconds += wait_stats["seconds"]
    progress.totals.rate_limits += wait_stats["events"]
    state_payload["transaction_snapshot"] = {
        "mode": "incremental",
        **journal.to_dict(),
        "catalog_protected": catalog_protected,
    }
    _atomic_json(state_file, state_payload)

    def checkpoint():
        # 详细记录已逐篇提交到 SQLite，处理中只发布小型进度文件。
        state_payload["processed_count"] = len(processed)
        state_payload["cumulative"] = asdict(progress.totals)
        _atomic_json(state_file, {**state_payload, "processed": {}})

    def finish_candidate():
        state_payload.pop("current_candidate", None)
        progress.display("候选", len(processed), len(candidates))
        if len(processed) % 25 == 0 or len(processed) == len(candidates):
            checkpoint()

    result_spec = NoteStore.NotesMetadataResultSpec(
        includeTitle=True,
        includeContentLength=True,
        includeCreated=True,
        includeUpdated=True,
        includeNotebookGuid=True,
    )
    sync_state = getattr(note_store, "getSyncState", None)
    def read_revision():
        if not sync_state:
            return None
        number = api_call(lambda: sync_state(token)).updateCount
        if type(number) is not int or number < 0:
            raise ValueError("服务端返回无效同步序号")
        return number

    revision = read_revision()
    pages = SearchPages(journal.transaction_dir, notebook_map, revision, _atomic_json)
    expanded_terms = expanded_query_terms(job.domains, job.aliases)
    for domain, canonical_keyword, query_term in expanded_terms:
        query = build_keyword_queries(
            (query_term,),
            job.since,
            until=job.until,
        )[0]
        note_filter = NoteStore.NoteFilter(
            words=query,
            order=NoteSortOrder.UPDATED,
            ascending=False,
        )
        def fetch_page(offset, limit, current_filter=note_filter):
            return api_call(lambda: note_store.findNotesMetadata(
                token, current_filter, offset, limit, result_spec,
            ))

        try:
            batch, total = pages.collect(query, fetch_page)
        except RateLimitBudgetExceeded:
            raise
        except RuntimeError as exc:
            if revision != read_revision():
                raise _SourceChanged(wait_stats["seconds"]) from exc
            raise
        search_stats.append(
            {
                "domain": domain,
                "canonical_keyword": canonical_keyword,
                "query_term": query_term,
                "total": total,
                "pulled": len(batch),
            }
        )
        progress.display("检索", len(search_stats), len(expanded_terms))
        if len(batch) != total:
            raise RuntimeError(
                f"关键词 {query_term} 分页不完整: {len(batch)}/{total}"
            )
        for metadata in batch:
            guid = str(metadata.guid)
            previous = candidates.get(guid)
            if (
                previous is None
                or _candidate_sort_key(metadata)
                > _candidate_sort_key(previous)
            ):
                candidates[guid] = metadata

    counts["unique_guids"] = len(candidates)
    state_payload["candidate_count"] = len(candidates)
    _atomic_json(state_file, state_payload)
    selected_titles = set()
    now = datetime.now().astimezone().isoformat(timespec="seconds")

    with progress.guard(state_file, state_payload), ExportCatalog(catalog_path) as catalog:
        attachments = AttachmentCache(job.vault, catalog.connection)
        cache_counts["bootstrapped"] = (
            bootstrap_keyword_catalog_from_vault(
                job,
                catalog,
                selection_hash,
                now,
                candidates,
            )
        )
        historical_title_notes = {}
        for domain in _known_vault_domains(job):
            root = job.vault / "30_精选资料" / domain
            for title, note in archived_title_owners(root).items():
                historical_title_notes.setdefault(title, []).append(
                    note
                )
        progress.remember_baseline(
            note.guid for notes in historical_title_notes.values() for note in notes
        )
        historical_title_owners = {
            title: max(
                notes,
                key=lambda note: archived_freshness_key(
                    note.updated,
                    note.created,
                    note.guid,
                ),
            )
            for title, notes in historical_title_notes.items()
        }
        older_title_paths = set()
        for metadata in sorted(
            candidates.values(),
            key=_candidate_sort_key,
            reverse=True,
        ):
            guid = str(metadata.guid)
            metadata_title = (metadata.title or "").strip()
            cached_any = catalog.get_keyword(guid, selection_hash)
            cached = catalog.get_keyword_current(
                guid,
                int(metadata.updated),
                selection_hash,
            )
            if cached is None and cached_any is not None:
                cache_counts["stale"] += 1

            if cached is not None:
                cache_counts["hits"] += 1
                catalog.mark_keyword_seen(guid, selection_hash, now)
                if cached.outcome == "rejected":
                    counts["rejected"] += 1
                    cache_counts["body_requests_saved"] += 1
                    processed[guid] = {
                        "outcome": "cached_rejected",
                        "title": metadata_title,
                    }
                    finish_candidate()
                    continue
                if cached.outcome == "duplicate_title" and (
                    metadata_title in selected_titles
                    or _historical_title_owner_is_fresher(
                        historical_title_owners, metadata_title, metadata
                    )
                ):
                    counts["duplicate_titles"] += 1
                    cache_counts["body_requests_saved"] += 1
                    processed[guid] = {
                        "outcome": "cached_duplicate_title",
                        "title": metadata_title,
                    }
                    finish_candidate()
                    continue
                if (
                    cached.outcome == "accepted"
                    and _historical_title_owner_is_fresher(
                        historical_title_owners,
                        metadata_title,
                        metadata,
                    )
                ):
                    duplicate = replace(
                        cached,
                        outcome="duplicate_title",
                        canonical_path=None,
                        last_seen_at=now,
                    )
                    catalog.upsert_keyword(duplicate)
                    counts["duplicate_titles"] += 1
                    cache_counts["body_requests_saved"] += 1
                    processed[guid] = {
                        "outcome": "cached_duplicate_title",
                        "title": metadata_title,
                    }
                    finish_candidate()
                    continue
                current = _keyword_catalog_path_is_current(job, cached, metadata)
                if (not current and metadata_title not in selected_titles
                        and _refresh_local_selection(job, catalog, cached, metadata, journal)):
                    current = True
                    cache_counts["local_reselected"] += 1
                if current:
                    if metadata_title in selected_titles:
                        duplicate = replace(
                            cached,
                            outcome="duplicate_title",
                            canonical_path=None,
                            last_seen_at=now,
                        )
                        catalog.upsert_keyword(duplicate)
                        counts["duplicate_titles"] += 1
                        processed[guid] = {
                            "outcome": "duplicate_title",
                            "title": metadata_title,
                        }
                    else:
                        selected_titles.add(metadata_title)
                        older_title_paths.update(
                            _older_historical_title_paths(
                                historical_title_notes,
                                metadata_title,
                                metadata,
                            )
                        )
                        counts["accepted"] += 1
                        materialization["already_exported"] += 1
                        processed[guid] = {
                            "outcome": "already_exported",
                            "title": metadata_title,
                            "primary_domain": cached.primary_domain,
                            "path": cached.canonical_path,
                        }
                    cache_counts["body_requests_saved"] += 1
                    finish_candidate()
                    continue

            counts["body_requests"] += 1
            progress.totals.body_requests += 1
            progress.persist()
            state_payload["current_candidate"] = {
                "guid": guid,
                "phase": "fetch_note",
                "updated_ms": int(metadata.updated),
            }
            checkpoint()
            note = api_call(
                lambda guid=guid: note_store.getNote(token, guid, True, False, False, False)
            )
            if note.guid != guid:
                raise RuntimeError("正文与搜索 ID 不一致，拒绝写入")
            if note.updated != metadata.updated:
                raise _SourceChanged(wait_stats["seconds"])
            state_payload["current_candidate"]["phase"] = "analyze_note"
            checkpoint()
            title = (note.title or "").strip()
            notebook_name = notebook_map.get(
                metadata.notebookGuid,
                "未知笔记本",
            )
            if cached is not None and cached.outcome == "accepted":
                summary, body_sha256 = _keyword_summary_and_hash(
                    note.content or ""
                )
                entry = replace(
                    cached,
                    title=note.title,
                    notebook_name=notebook_name,
                    summary=summary,
                    body_sha256=body_sha256,
                    canonical_path=None,
                    last_fetched_at=now,
                    last_seen_at=now,
                )
                catalog.upsert_keyword(entry)
            else:
                assessment = assess_keyword_union(
                    note.title,
                    note.content or "",
                    job.domains,
                    job.aliases,
                )
                existing_first = (
                    cached_any.first_fetched_at
                    if cached_any is not None
                    else now
                )
                outcome = (
                    "accepted"
                    if assessment.matched
                    else "rejected"
                )
                entry = _keyword_entry_from_note(
                    note=note,
                    metadata=metadata,
                    notebook_name=notebook_name,
                    selection_hash=selection_hash,
                    assessment=assessment,
                    outcome=outcome,
                    canonical_path=None,
                    first_fetched_at=existing_first,
                    now=now,
                )
                catalog.upsert_keyword(entry)

            if entry.outcome == "rejected":
                counts["rejected"] += 1
                processed[guid] = {
                    "outcome": "rejected",
                    "title": title,
                }
                if verbose:
                    print(f"[拒绝] {title}: 未命中关键词边界")
                finish_candidate()
                continue

            if _historical_title_owner_is_fresher(
                historical_title_owners,
                title,
                metadata,
            ):
                duplicate = replace(
                    entry,
                    outcome="duplicate_title",
                    canonical_path=None,
                    last_seen_at=now,
                )
                catalog.upsert_keyword(duplicate)
                counts["duplicate_titles"] += 1
                processed[guid] = {
                    "outcome": "duplicate_title",
                    "title": title,
                }
                finish_candidate()
                continue

            if title in selected_titles:
                duplicate = replace(
                    entry,
                    outcome="duplicate_title",
                    canonical_path=None,
                    last_seen_at=now,
                )
                catalog.upsert_keyword(duplicate)
                counts["duplicate_titles"] += 1
                processed[guid] = {
                    "outcome": "duplicate_title",
                    "title": title,
                }
                finish_candidate()
                continue

            selected_titles.add(title)
            target = job.target_for(entry.primary_domain)
            state_payload["current_candidate"]["phase"] = "fetch_resources"
            checkpoint()
            resource_before = asdict(attachments.stats)
            def read_full(current_guid=guid, version=metadata.updated):
                full = api_call(lambda: note_store.getNote(
                    token, current_guid, False, True, False, False
                ))
                if full.updated != version:
                    raise _SourceChanged(wait_stats["seconds"])
                return full

            attachments.hydrate(
                note,
                lambda resource_id: api_call(lambda: note_store.getResourceData(token, resource_id)),
                read_full,
            )
            progress.totals.resource_requests += attachments.stats.requests - resource_before["requests"]
            progress.totals.downloaded_bytes += (
                attachments.stats.downloaded_bytes - resource_before["downloaded_bytes"]
            )
            state_payload["current_candidate"]["phase"] = "materialize"
            checkpoint()
            exported_path = export_note_to_obsidian(
                note,
                notebook_name=notebook_name,
                target_dir=target,
                domain=entry.primary_domain,
                selection_mode="keyword_union",
                matched_keywords=entry.matched_keywords,
                selection_hash=selection_hash,
                journal=journal,
                attachment_cache=attachments,
            )
            canonical_path = exported_path.relative_to(
                job.vault
            ).as_posix()
            entry = replace(
                entry,
                canonical_path=canonical_path,
                last_seen_at=now,
            )
            catalog.upsert_keyword(entry)
            older_title_paths.update(
                _older_historical_title_paths(
                    historical_title_notes,
                    title,
                    metadata,
                )
            )
            counts["accepted"] += 1
            materialization["written"] += 1
            progress.totals.writes += 1
            progress.persist()
            processed[guid] = {
                "outcome": "accepted",
                "title": title,
                "primary_domain": entry.primary_domain,
                "path": canonical_path,
            }
            finish_candidate()

        expected_candidates = {
            guid: int(metadata.updated)
            for guid, metadata in candidates.items()
        }
        cache_counts["rows_for_candidates"] = (
            catalog.count_keyword_current(
                expected_candidates,
                selection_hash,
            )
        )
        reconciliation = reconcile_keyword_outputs(
            job,
            catalog,
            selection_hash,
            task_id,
            expected_candidates=expected_candidates,
            older_title_paths=older_title_paths,
            journal=journal,
        )
        catalog_stats = catalog.keyword_stats(selection_hash)
        candidate_manifest = [
            {
                "guid": guid,
                "updated_ms": int(metadata.updated),
                "outcome": (
                    catalog.get_keyword_current(
                        guid,
                        int(metadata.updated),
                        selection_hash,
                    ).outcome
                ),
            }
            for guid, metadata in sorted(candidates.items())
        ]

    finalization_domains = tuple(
        dict.fromkeys(
            (
                *job.domains,
                *(
                    item["primary_domain"]
                    for item in processed.values()
                    if item.get("primary_domain")
                ),
                *reconciliation["affected_domains"],
            )
        )
    )
    for domain in finalization_domains:
        target = job.vault / "30_精选资料" / domain
        target.mkdir(parents=True, exist_ok=True)
        finalization = finalize_knowledge_base(
            target,
            domain=domain,
            journal=journal,
        )
        if finalization.errors:
            raise RuntimeError(
                f"{domain} 索引重建失败: {'; '.join(finalization.errors)}"
            )

    integrity = scan_keyword_export_integrity(
        job.vault,
        domains=_known_vault_domains(job),
        since=datetime.combine(job.since, time.min),
        until=datetime.combine(job.until, time.min),
        selection_hash=selection_hash,
        catalog_path=catalog_path,
        expected_candidates=expected_candidates,
        canonical_keywords=tuple(
            keyword
            for keywords in job.domains.values()
            for keyword in keywords
        ),
    )
    searches_complete = all(
        item["pulled"] == item["total"]
        for item in search_stats
    )
    candidate_cache_complete = (
        cache_counts["rows_for_candidates"] == counts["unique_guids"]
    )
    integrity_summary = _keyword_integrity_summary(integrity)
    materialization["attachment_references"] = sum(
        domain.image_references
        for domain in integrity.domains.values()
    )
    keyword_stats = []
    for domain, keywords in job.domains.items():
        for canonical_keyword in keywords:
            matching = [
                item
                for item in search_stats
                if (
                    item["domain"] == domain
                    and item["canonical_keyword"] == canonical_keyword
                )
            ]
            keyword_stats.append(
                {
                    "domain": domain,
                    "canonical_keyword": canonical_keyword,
                    "query_terms": [
                        item["query_term"]
                        for item in matching
                    ],
                    "total": sum(item["total"] for item in matching),
                    "pulled": sum(item["pulled"] for item in matching),
                }
            )

    # 约束: 最后一轮检索和验收之间发生源端变更时，不提交过时的候选集。
    end_revision = read_revision()
    checked_at = datetime.now().astimezone().isoformat(timespec="seconds")
    if revision != end_revision:
        raise _SourceChanged(wait_stats["seconds"])
    journal.seal()
    accepted_guids = {item["guid"] for item in candidate_manifest if item["outcome"] == "accepted"}
    changed = set(journal.changed_paths())
    changed_guids = {guid for guid, item in processed.items() if item.get("path") in changed}
    totals_match = (
        len(processed) == len(candidate_manifest) == counts["unique_guids"]
        == counts["accepted"] + counts["rejected"] + counts["duplicate_titles"]
        and len(accepted_guids) == counts["accepted"]
    )
    report = {
        "ok": (
            searches_complete
            and candidate_cache_complete
            and totals_match
            and integrity.ok
        ),
        "job": {
            "id": task_id,
            "since": job.since.isoformat(),
            "until": job.until.isoformat(),
            "vault": str(job.vault),
            "selection_mode": job.selection_mode,
            "domains": {
                domain: list(keywords)
                for domain, keywords in job.domains.items()
            },
        },
        "selection": {
            "mode": "keyword_union",
            "hash": selection_hash,
            "canonical_keyword_count": sum(
                len(keywords)
                for keywords in job.domains.values()
            ),
            "query_term_count": len(expanded_terms),
            "keywords": keyword_stats,
        },
        "searches": search_stats,
        "pages": {"reused": pages.reused, "fetched": pages.fetched},
        "resources": asdict(attachments.stats),
        "totals_match": totals_match,
        "source_check": {"revision": end_revision, "checked_at": checked_at,
                         "verified": end_revision is not None},
        "searches_complete": searches_complete,
        "candidates": counts,
        "candidate_manifest": candidate_manifest,
        "cache": cache_counts,
        "materialization": materialization,
        "reconciliation": reconciliation,
        "transaction_snapshot": {
            "mode": "incremental",
            **journal.to_dict(),
            "catalog_protected": catalog_protected,
            "path": str(journal.transaction_dir),
        },
        "rate_limit": wait_stats,
        "catalog": catalog_stats,
        "integrity": integrity.to_dict(),
        "integrity_summary": integrity_summary,
    }
    report["git_history"] = {
        "enabled": git_baseline.enabled,
        "branch": git_baseline.branch,
        "commit": git_baseline.head,
        "tracked_paths": 0,
        "pushed": False,
        "status": "pending" if report["ok"] else "skipped",
    }
    report["legacy_snapshot_cleanup"] = {
        "executed": False,
        "reason": "export_validation_failed" if not report["ok"] else "pending",
    }
    if report["ok"]:
        try:
            git_history = commit_transaction(
                job.vault,
                journal,
                git_baseline,
                (
                    "同步印象笔记关键词导出："
                    f"{job.since.isoformat()} 至 {(job.until - timedelta(days=1)).isoformat()}"
                ),
            )
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            report["ok"] = False
            report["git_history"] = {
                "enabled": git_baseline.enabled,
                "branch": git_baseline.branch,
                "commit": git_baseline.head,
                "tracked_paths": 0,
                "pushed": False,
                "status": "failed",
                "error": str(exc),
            }
            report["legacy_snapshot_cleanup"] = {
                "executed": False,
                "reason": "git_commit_failed",
            }
        else:
            report["git_history"] = git_history.to_dict()
            journal.mark_committed(git_history.commit)
            report["transaction_snapshot"] = {
                "mode": "incremental",
                **journal.to_dict(),
                "catalog_protected": catalog_protected,
                "path": str(journal.transaction_dir),
            }
            try:
                deleted_transactions = prune_committed_transactions(
                    job.vault,
                    state_root,
                    current_job_id=task_id,
                )
            except OSError as exc:
                report["transaction_pruning"] = {
                    "deleted": [],
                    "error": str(exc),
                }
            else:
                report["transaction_pruning"] = {
                    "deleted": deleted_transactions,
                }
            if git_history.enabled:
                try:
                    cleanup = prune_legacy_export_snapshots(
                        job.vault,
                        state_root / "snapshots",
                    )
                except (OSError, ValueError) as exc:
                    report["ok"] = False
                    report["legacy_snapshot_cleanup"] = {
                        "executed": False,
                        "reason": "cleanup_failed",
                        "error": str(exc),
                    }
                else:
                    report["legacy_snapshot_cleanup"] = cleanup.to_dict()
            else:
                report["legacy_snapshot_cleanup"] = {
                    "executed": False,
                    "reason": "git_disabled",
                }
    progress.persist()
    report["cumulative"] = progress.summary(accepted_guids, changed_guids)
    state_payload["cumulative"] = report["cumulative"]
    state_payload["transaction_snapshot"] = report["transaction_snapshot"]
    state_payload["processed_count"] = len(processed)
    _atomic_json(state_file, state_payload)
    _atomic_json(report_file, report)
    return report


def run_export_job(
    job,
    note_store,
    token,
    *,
    catalog_path,
    state_file,
    report_file,
    rate_limit_mode="wait",
    max_rate_limit_wait=3600,
    verbose=False,
):
    if job.selection_mode == "keyword_union":
        remaining = max_rate_limit_wait
        for attempt in range(3):
            try:
                return _run_keyword_union_job(
                    job,
                    note_store,
                    token,
                    catalog_path=catalog_path,
                    state_file=state_file,
                    report_file=report_file,
                    rate_limit_mode=rate_limit_mode,
                    max_rate_limit_wait=remaining,
                    verbose=verbose,
                    rescan=attempt > 0,
                )
            except _SourceChanged as exc:
                if attempt == 2:
                    raise
                remaining = max(0, remaining - exc.waited)
                print(f"源端已变化，开始第 {attempt + 1} 次补扫", flush=True)
    return _run_domain_gate_job(
        job,
        note_store,
        token,
        catalog_path=catalog_path,
        state_file=state_file,
        report_file=report_file,
        rate_limit_mode=rate_limit_mode,
        max_rate_limit_wait=max_rate_limit_wait,
        verbose=verbose,
    )


def _run_domain_gate_job(
    job,
    note_store,
    token,
    *,
    catalog_path,
    state_file,
    report_file,
    rate_limit_mode="wait",
    max_rate_limit_wait=3600,
    verbose=False,
):
    """执行一个多领域任务并返回与落盘一致的验收报告。"""
    policy_hash = domain_policy_hash()
    wait_stats = {"events": 0, "seconds": 0}
    processed = {}
    search_stats = []
    candidate_hits = {}
    candidates = {}
    counts = {
        "unique_guids": 0,
        "body_requests": 0,
        "catalog_hits": 0,
        "catalog_stale": 0,
        "catalog_bootstrapped": 0,
        "body_requests_saved": 0,
        "accepted": 0,
        "rejected": 0,
        "already_exported": 0,
        "duplicate_titles": 0,
    }

    state_payload = {
        "version": 1,
        "job_id": _job_id(job),
        "policy_hash": policy_hash,
        "processed": processed,
    }
    _atomic_json(state_file, state_payload)

    def on_wait(seconds):
        wait_stats["events"] += 1
        wait_stats["seconds"] += seconds
        print(f"API 限流，等待 {seconds} 秒后继续")

    def api_call(operation):
        remaining = max(0, max_rate_limit_wait - wait_stats["seconds"])
        return call_with_rate_limit_retry(
            operation,
            mode=rate_limit_mode,
            max_wait_seconds=remaining,
            on_wait=on_wait,
        )

    result_spec = NoteStore.NotesMetadataResultSpec(
        includeTitle=True,
        includeContentLength=True,
        includeCreated=True,
        includeUpdated=True,
        includeNotebookGuid=True,
    )
    for domain, keywords in job.domains.items():
        queries = build_keyword_queries(
            keywords,
            job.since,
            until=job.until,
        )
        for keyword, query in zip(keywords, queries):
            note_filter = NoteStore.NoteFilter(
                words=query,
                order=NoteSortOrder.UPDATED,
                ascending=False,
            )
            batch, total = api_call(
                lambda note_filter=note_filter: find_all_notes_metadata(
                    note_store,
                    token,
                    note_filter,
                    result_spec,
                )
            )
            search_stats.append(
                {
                    "domain": domain,
                    "keyword": keyword,
                    "total": total,
                    "pulled": len(batch),
                }
            )
            if len(batch) != total:
                raise RuntimeError(
                    f"关键词 {keyword} 未完整拉取：{len(batch)}/{total}"
                )
            for metadata in batch:
                guid = str(metadata.guid)
                candidate_hits.setdefault(guid, set()).add((domain, keyword))
                previous = candidates.get(guid)
                if (
                    previous is None
                    or _candidate_sort_key(metadata)
                    > _candidate_sort_key(previous)
                ):
                    candidates[guid] = metadata

    counts["unique_guids"] = len(candidates)
    notebooks = api_call(lambda: note_store.listNotebooks(token))
    notebook_map = {item.guid: item.name for item in notebooks}
    selected_titles = set()
    now = datetime.now().astimezone().isoformat(timespec="seconds")

    with ExportCatalog(catalog_path) as catalog:
        counts["catalog_bootstrapped"] = bootstrap_catalog_from_vault(
            job,
            catalog,
            policy_hash,
            now,
        )
        for metadata in sorted(
            candidates.values(),
            key=_candidate_sort_key,
            reverse=True,
        ):
            guid = str(metadata.guid)
            title = (metadata.title or "").strip()
            if title in selected_titles:
                counts["duplicate_titles"] += 1
                processed[guid] = {
                    "outcome": "duplicate_title",
                    "title": title,
                }
                _atomic_json(state_file, state_payload)
                continue

            cached_any = catalog.get(guid)
            cached = catalog.get_current(
                guid,
                int(metadata.updated),
                policy_hash,
            )
            if cached is None and cached_any is not None:
                counts["catalog_stale"] += 1
            if cached is not None:
                counts["catalog_hits"] += 1
                catalog.mark_seen(guid, now)
                if cached.outcome == "rejected":
                    if (
                        not cached.primary_domain
                        or cached.primary_domain not in job.domains
                    ):
                        counts["rejected"] += 1
                        counts["body_requests_saved"] += 1
                        processed[guid] = {
                            "outcome": "cached_rejected",
                            "title": title,
                            "primary_domain": cached.primary_domain,
                        }
                        _atomic_json(state_file, state_payload)
                        continue
                if cached.primary_domain not in job.domains:
                    counts["rejected"] += 1
                    counts["body_requests_saved"] += 1
                    processed[guid] = {
                        "outcome": "cached_outside_job",
                        "title": title,
                        "primary_domain": cached.primary_domain,
                    }
                    _atomic_json(state_file, state_payload)
                    continue
                if _catalog_path_is_current(job, cached, metadata):
                    selected_titles.add(title)
                    counts["already_exported"] += 1
                    counts["body_requests_saved"] += 1
                    processed[guid] = {
                        "outcome": "already_exported",
                        "title": title,
                        "primary_domain": cached.primary_domain,
                        "path": cached.canonical_path,
                    }
                    _atomic_json(state_file, state_payload)
                    continue

            counts["body_requests"] += 1
            note = api_call(
                lambda guid=guid: note_store.getNote(
                    token,
                    guid,
                    True,
                    True,
                    True,
                    True,
                )
            )
            body, scores, evidence, labels, summary = _content_analysis(
                note.content or ""
            )
            assessment = assess_primary_domain(
                title=note.title,
                content=note.content or "",
                allowed_domains=tuple(job.domains),
            )
            existing_first = (
                cached_any.first_fetched_at
                if cached_any is not None
                else now
            )
            if not assessment.matched:
                counts["rejected"] += 1
                catalog.upsert(
                    CatalogEntry(
                        guid=guid,
                        updated_ms=int(metadata.updated),
                        title=note.title,
                        created_ms=int(metadata.created),
                        notebook_name=notebook_map.get(
                            metadata.notebookGuid,
                            "未知笔记本",
                        ),
                        summary=summary,
                        body_sha256=hashlib.sha256(
                            body.encode("utf-8")
                        ).hexdigest(),
                        policy_hash=policy_hash,
                        outcome="rejected",
                        primary_domain=(
                            assessment.domain or None
                        ),
                        domain_labels=labels,
                        scores=scores,
                        evidence=evidence,
                        canonical_path=None,
                        first_fetched_at=existing_first,
                        last_fetched_at=now,
                        last_seen_at=now,
                    )
                )
                processed[guid] = {
                    "outcome": "rejected",
                    "title": title,
                    "reason": assessment.reason,
                }
                if verbose:
                    print(f"[拒绝] {title}: {assessment.reason}")
                _atomic_json(state_file, state_payload)
                continue

            selected_titles.add(title)
            target = job.target_for(assessment.domain)
            exported_path = export_note_to_obsidian(
                note,
                notebook_name=notebook_map.get(
                    metadata.notebookGuid,
                    "未知笔记本",
                ),
                target_dir=target,
                domain=assessment.domain,
            )
            canonical_path = exported_path.relative_to(job.vault).as_posix()
            counts["accepted"] += 1
            catalog.upsert(
                CatalogEntry(
                    guid=guid,
                    updated_ms=int(metadata.updated),
                    title=note.title,
                    created_ms=int(metadata.created),
                    notebook_name=notebook_map.get(
                        metadata.notebookGuid,
                        "未知笔记本",
                    ),
                    summary=summary,
                    body_sha256=hashlib.sha256(
                        body.encode("utf-8")
                    ).hexdigest(),
                    policy_hash=policy_hash,
                    outcome="accepted",
                    primary_domain=assessment.domain,
                    domain_labels=labels,
                    scores=scores,
                    evidence=evidence,
                    canonical_path=canonical_path,
                    first_fetched_at=existing_first,
                    last_fetched_at=now,
                    last_seen_at=now,
                )
            )
            processed[guid] = {
                "outcome": "accepted",
                "title": title,
                "primary_domain": assessment.domain,
                "path": canonical_path,
            }
            _atomic_json(state_file, state_payload)

        catalog_stats = catalog.stats()

    for domain in job.domains:
        target = job.target_for(domain)
        target.mkdir(parents=True, exist_ok=True)
        finalization = finalize_knowledge_base(target, domain=domain)
        if finalization.errors:
            raise RuntimeError(
                f"{domain} 索引重建失败: {'; '.join(finalization.errors)}"
            )

    integrity = scan_export_integrity(
        job.vault,
        domains=_known_vault_domains(job),
        since=datetime.combine(job.since, time.min),
        until=datetime.combine(job.until, time.min),
    )
    report = {
        "ok": integrity.ok,
        "job": {
            "id": _job_id(job),
            "since": job.since.isoformat(),
            "until": job.until.isoformat(),
            "vault": str(job.vault),
            "domains": {
                domain: list(keywords)
                for domain, keywords in job.domains.items()
            },
        },
        "searches": search_stats,
        "candidates": counts,
        "rate_limit": wait_stats,
        "catalog": catalog_stats,
        "integrity": integrity.to_dict(),
    }
    _atomic_json(report_file, report)
    return report


def positive_int_or_zero(value):
    parsed = int(value)
    if parsed < 0:
        raise argparse.ArgumentTypeError("必须大于或等于 0")
    return parsed


def _state_output_path(value, default, paths, description):
    return require_path_within_vault(
        value or default,
        paths.vault,
        description,
        allowed_root=paths.root,
    )


def main():
    configure_utf8_output()
    parser = argparse.ArgumentParser(
        description="按任务文件执行印象笔记大规模多领域导出"
    )
    parser.add_argument("--job", type=Path, required=True)
    parser.add_argument(
        "--catalog",
        type=Path,
    )
    parser.add_argument("--state-file", type=Path)
    parser.add_argument("--report-file", type=Path)
    parser.add_argument(
        "--rate-limit-mode",
        choices=("wait", "stop"),
        default="wait",
    )
    parser.add_argument(
        "--max-rate-limit-wait",
        type=positive_int_or_zero,
        default=3600,
    )
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    try:
        vault = load_vault_root()
        paths = VaultStatePaths.for_vault(vault)
        payload = _read_job_payload(args.job)
        job = _job_from_payload(payload, vault)
        task_id = _job_id(job)
        catalog = _state_output_path(
            args.catalog,
            paths.catalog,
            paths,
            "目录文件",
        )
        state_file = _state_output_path(
            args.state_file,
            paths.runs / f"multi-export-{task_id}.json",
            paths,
            "运行状态文件",
        )
        report_file = _state_output_path(
            args.report_file,
            paths.reports / f"{task_id}.json",
            paths,
            "验收报告文件",
        )
        with runtime_write_lock(paths, task_id):
            migrate_legacy_state(paths, REPO_ROOT / ".state")
            _adopt_legacy_job_state(paths, job, payload)
            token, note_store_url = load_config()
            if not token or not note_store_url:
                parser.error("未找到 EVERNOTE_TOKEN 或 EVERNOTE_NOTESTORE_URL")
            note_store = create_note_store(note_store_url, token)
            report = run_export_job(
                job,
                note_store,
                token,
                catalog_path=catalog,
                state_file=state_file,
                report_file=report_file,
                rate_limit_mode=args.rate_limit_mode,
                max_rate_limit_wait=args.max_rate_limit_wait,
                verbose=args.verbose,
            )
    except ValueError as exc:
        parser.error(str(exc))
    except RateLimitBudgetExceeded as exc:
        print(f"限流等待预算不足，已保留断点：{exc}")
        return 75

    counts = report["candidates"]
    if job.selection_mode == "keyword_union":
        cache = report["cache"]
        materialization = report["materialization"]
        print(
            "候选 {unique_guids}，接受 {accepted}，拒绝 {rejected}，"
            "同标题重复 {duplicate_titles}，正文请求 {body_requests}，"
            "缓存命中 {hits}，节省正文请求 {body_requests_saved}，"
            "实际写入 {written}"
            .format(
                **counts,
                **cache,
                **materialization,
            )
        )
    else:
        print(
            "候选 {unique_guids}，正文请求 {body_requests}，"
            "目录命中 {catalog_hits}，节省正文请求 {body_requests_saved}"
            .format(**counts)
        )
    if "cumulative" in report:
        print("累计 {attempts} 轮，新增 {added}，更新 {updated}，未变 {unchanged}，"
              "合计耗时 {elapsed_seconds} 秒".format(**report["cumulative"]))
    print(f"验收报告：{report_file}")
    if not report["ok"]:
        print("导出已结束，但完整性验收未通过")
        return 1
    print("大规模多领域导出及完整性验收完成")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
