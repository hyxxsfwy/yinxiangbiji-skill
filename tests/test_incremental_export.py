"""以临时 Vault 和假 NoteStore 检查关键词任务的跨轮状态。"""
import json
import unittest
from unittest.mock import patch

from scripts import export_multi_domain as export
from tests.support import workspace_temp_dir
from tests.test_export_multi_domain import FakeNoteStore, keyword_union_payload, metadata, full_note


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

    def test_preflight_stops_before_search_when_disk_full(self):
        with workspace_temp_dir() as vault, patch("scripts.export_multi_domain.shutil.disk_usage") as disk:
            disk.return_value.free = 0
            store = FakeNoteStore({}, {})
            with self.assertRaisesRegex(OSError, "剩余空间"):
                run(vault, store)
            self.assertFalse(store.search_calls)
