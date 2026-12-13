"""以临时 Vault 和假 NoteStore 检查关键词任务的跨轮状态。"""
import json
import unittest
from unittest.mock import patch

from scripts import export_multi_domain as export
from tests.support import workspace_temp_dir
from tests.test_export_multi_domain import FakeNoteStore, full_note, keyword_union_payload, metadata


def run(vault, store, payload=None, **options):
    job = export.normalize_job(payload or keyword_union_payload(), vault)
    return export.run_export_job(
        job, store, "test", catalog_path=vault / ".state/yinxiang-notes/catalog.sqlite3",
        state_file=vault / "run.json", report_file=vault / "report.json", **options,
    )


class IncrementalTests(unittest.TestCase):
    def test_order_affects_identity_and_legacy_resume(self):
        with workspace_temp_dir() as vault:
            payload = keyword_union_payload()
            job = export.normalize_job(payload, vault)
            payload["domains"] = dict(reversed(list(payload["domains"].items())))
            other = export.normalize_job(payload, vault)
            self.assertNotEqual(export._job_id(job), export._job_id(other))
            old = export._v2_job_id(job)
            root = vault / ".state/yinxiang-notes/transactions" / old
            root.mkdir(parents=True)
            (root / "manifest.json").write_text(json.dumps({
                "state": "in_progress",
                "selection_hash": export.keyword_selection_hash(job.domains, job.aliases),
            }), encoding="utf-8")
            self.assertEqual(export._job_id(job), old)
            self.assertNotEqual(export._job_id(other), old)

    def test_repeat_gets_new_transaction_baseline(self):
        with workspace_temp_dir() as vault:
            note = metadata("a", "AI", 1780000000000)
            store = FakeNoteStore({"AI": [note]}, {"a": full_note(note, "<en-note>AI</en-note>")})
            first = run(vault, store)
            second = run(vault, store)
            self.assertTrue(first["ok"] and second["ok"])
            self.assertGreater(first["transaction_snapshot"]["changed_paths"], 0)
            self.assertEqual(second["transaction_snapshot"]["changed_paths"], 0)
            self.assertEqual(store.body_calls, ["a"])

    def test_same_title_variants_and_exact_copy_survive_rerun(self):
        with workspace_temp_dir() as vault:
            items = [metadata(g, "视频号", 1780000000000 + i) for i, g in enumerate("abc")]
            notes = {m.guid: full_note(m, f"<en-note>AI {m.guid == 'a'}</en-note>") for m in items}
            store = FakeNoteStore({"AI": items}, notes)
            first = run(vault, store)
            self.assertTrue(first["ok"], first)
            self.assertEqual(first["selection"]["duplicates"], {"b": "c"})
            self.assertEqual(first["candidates"]["accepted"], 2)
            self.assertEqual(len(list(vault.rglob("视频号*.md"))), 2)
            store.forbid_body = True
            second = run(vault, store)
            self.assertTrue(second["ok"], second)
            self.assertEqual(second["transaction_snapshot"]["changed_paths"], 0)
            self.assertEqual(second["cumulative"]["added"], 0)
            self.assertEqual(second["selection"]["duplicates"], {"b": "c"})
            from scripts.knowledge_base import finalize_knowledge_base
            finalize_knowledge_base(vault / "30_精选资料/AI")
            self.assertEqual(len(list(vault.rglob("视频号*.md"))), 2)

    def test_digest_includes_resource_multiplicity_and_links(self):
        from types import SimpleNamespace
        note = full_note(metadata("a", "AI", 1780000000000), "<en-note>AI</en-note>")
        before = export.content_digest(note)
        note.content = '<en-note><a href="https://example.org">AI</a></en-note>'
        link = export.content_digest(note)
        note.resources = [SimpleNamespace(data=SimpleNamespace(bodyHash=b"a" * 16))]
        image = export.content_digest(note)
        note.resources *= 2
        self.assertEqual(len({before, link, image, export.content_digest(note)}), 4)

    def test_preflight_stops_before_search_when_disk_full(self):
        with workspace_temp_dir() as vault, patch("scripts.export_multi_domain.shutil.disk_usage") as disk:
            disk.return_value.free = 0
            store = FakeNoteStore({}, {})
            with self.assertRaisesRegex(OSError, "剩余空间"):
                run(vault, store)
            self.assertFalse(store.search_calls)

    def test_partial_query_resume_invalidates_on_server_change(self):
        from types import SimpleNamespace

        from scripts.search_checkpoint import SearchPages

        with workspace_temp_dir() as vault:
            calls = []

            def fetch(offset, limit):
                calls.append(offset)
                if len(calls) == 2:
                    raise TimeoutError()
                return SimpleNamespace(
                    notes=[metadata(str(offset), "AI", 1780000000000)], totalNotes=2,
                )

            def pages(revision):
                return SearchPages(vault, ["book"], revision, export._atomic_json)

            with self.assertRaises(TimeoutError):
                pages(2).collect("AI", fetch)
            resumed = pages(2)
            self.assertEqual(len(resumed.collect("AI", fetch)[0]), 2)
            self.assertEqual(calls, [0, 1, 1])
            self.assertEqual(resumed.reused, 1)
            pages(3).collect("AI", fetch)
            self.assertEqual(calls[-2:], [0, 1])
            next(vault.glob("page-*-0.json")).write_text("{}", encoding="utf-8")
            pages(3).collect("AI", fetch)
            self.assertEqual(calls[-1], 0)

    def test_duplicate_page_cannot_pass_by_count_alone(self):
        from types import SimpleNamespace

        from scripts.search_checkpoint import SearchPages

        with workspace_temp_dir() as vault:
            pages = SearchPages(vault, [], 0, export._atomic_json)
            item = metadata("same", "AI", 1780000000000)
            with self.assertRaisesRegex(RuntimeError, "重复"):
                pages.collect("AI", lambda *_: SimpleNamespace(totalNotes=2, notes=[item, item]))

    def test_reselection_keeps_body_links_and_reuses_unchanged_source(self):
        with workspace_temp_dir() as vault:
            item = metadata("a", "AI", 1780000000000)
            store = FakeNoteStore({"AI": [item]}, {"a": full_note(item, "<en-note>AI MCP</en-note>")})
            first = run(vault, store)
            self.assertTrue(first["ok"])
            path = next(vault.rglob("AI.md"))
            links = "\n## 相关笔记\n\n<!-- llmwiki:auto-links:start -->\n[[Codex]]\n<!-- llmwiki:auto-links:end -->\n"
            path.write_bytes(path.read_bytes() + links.encode())
            original_body = path.read_bytes().split(b"---", 2)[2]
            payload = keyword_union_payload()
            payload["domains"]["AI"]["keywords"].extend(["MCP", "Codex"])
            store.forbid_body = True
            second = run(vault, store, payload)
            self.assertTrue(second["ok"])
            self.assertEqual(second["cache"]["local_reselected"], 1)
            self.assertEqual(path.read_bytes().split(b"---", 2)[2], original_body)
            fields, _ = export._split_frontmatter(path.read_text(encoding="utf-8"))
            self.assertEqual(json.loads(fields["matched_keywords"]), ["AI", "MCP"])
            store.forbid_body = False
            item.updated += 1000
            store.notes["a"] = full_note(item, "<en-note>AI changed</en-note>")
            self.assertTrue(run(vault, store, payload)["ok"])
            self.assertEqual(store.body_calls, ["a", "a"])

    def test_cumulative_counts_across_interrupted_fetch(self):
        with workspace_temp_dir() as vault:
            one = metadata("a", "AI first", 1780000000000)
            two = metadata("b", "AI second", 1779000000000)
            store = FakeNoteStore({"AI": [one, two]}, {"a": full_note(one, "<en-note>AI</en-note>")})
            with self.assertRaises(KeyError):
                run(vault, store)
            store.notes["b"] = full_note(two, "<en-note>AI</en-note>")
            result = run(vault, store)
            self.assertTrue(result["ok"])
            self.assertEqual(result["materialization"]["written"], 1)
            self.assertEqual(result["cumulative"]["writes"], 2)
            self.assertEqual(result["cumulative"]["body_requests"], 3)
            self.assertEqual(result["cumulative"]["added"], 2)
            self.assertEqual(result["cumulative"]["attempts"], 2)
            self.assertEqual(run(vault, store)["cumulative"]["unchanged"], 2)

    def test_final_sweep_includes_new_note_and_reuses_first_body(self):
        from types import SimpleNamespace

        with workspace_temp_dir() as vault:
            first = metadata("first", "AI first", 1780000000000)
            newer = metadata("new", "AI newer", 1780000001000)
            store = FakeNoteStore(
                {"AI": [first]}, {n.guid: full_note(n, "<en-note>AI</en-note>") for n in (first, newer)}
            )
            revisions = iter([1, 2, 2, 2])

            def state(token):
                revision = next(revisions)
                if revision == 2:
                    store.searches["AI"] = [newer, first]
                return SimpleNamespace(updateCount=revision)

            store.getSyncState = state
            report = run(vault, store)
            self.assertTrue(report["ok"])
            self.assertEqual(report["source_check"]["revision"], 2)
            self.assertEqual(report["cumulative"]["rescans"], 1)
            self.assertEqual(report["cumulative"]["added"], 2)
            self.assertEqual(store.body_calls, ["first", "new"])

    def test_continuous_updates_bound_sweeps_and_keep_transaction(self):
        from types import SimpleNamespace

        with workspace_temp_dir() as vault:
            store = FakeNoteStore({}, {})
            revisions = iter(range(6))
            store.getSyncState = lambda _: SimpleNamespace(updateCount=next(revisions))
            with self.assertRaisesRegex(RuntimeError, "已保留事务"):
                run(vault, store)
            self.assertFalse((vault / "report.json").exists())
            store.getSyncState = lambda _: SimpleNamespace(updateCount=6)
            self.assertTrue(run(vault, store)["ok"])

    def test_locked_destination_preserves_original_text(self):
        from scripts.atomic_files import publish_text

        with workspace_temp_dir() as vault:
            path = vault / "目录索引.md"
            path.write_bytes(b"before")
            with patch("scripts.atomic_files.time.sleep"), patch(
                "scripts.atomic_files.Path.replace", side_effect=PermissionError()
            ), self.assertRaises(PermissionError):
                publish_text(path, "after")
            self.assertEqual(path.read_bytes(), b"before")
            self.assertEqual(list(vault.iterdir()), [path])

    def test_status_does_not_contact_server_or_write_files(self):
        import io
        import sys
        from contextlib import redirect_stdout

        with workspace_temp_dir() as vault:
            (vault / ".obsidian").mkdir()
            job = vault / "job.json"
            job.write_text(json.dumps(keyword_union_payload()), encoding="utf-8")
            root = vault / ".state/yinxiang-notes"
            store = FakeNoteStore({}, {})

            def status():
                stream = io.StringIO()
                with (
                    patch.object(export, "load_vault_root", return_value=vault),
                    patch.object(export, "load_config", side_effect=AssertionError("只读不取凭据")),
                    patch.object(sys, "argv", ["export", "--job", str(job), "--status"]),
                    patch.object(export, "configure_utf8_output"),
                    redirect_stdout(stream),
                ):
                    self.assertEqual(export.main(), 0)
                return json.loads(stream.getvalue())

            self.assertFalse(status()["verified_ranges"])
            self.assertFalse(root.exists())
            item = metadata("a", "AI", 1780000000000)
            store.searches["AI"] = [item]
            with self.assertRaises(KeyError):
                run(vault, store)
            pending = status()
            self.assertEqual(pending["pending"], [pending["job_id"]])
            store.notes["a"] = full_note(item, "<en-note>AI</en-note>")
            report = run(vault, store)
            reports = root / "reports"
            reports.mkdir(exist_ok=True)
            (reports / (report["job"]["id"] + ".json")).write_text(json.dumps(report), encoding="utf-8")
            self.assertEqual(status()["verified_ranges"], [["2026-04-01", "2026-08-01"]])
            self.assertFalse(status()["pending"])
