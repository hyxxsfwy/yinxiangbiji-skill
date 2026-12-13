"""验证独立下载、批量回退、跨轮校验与拒绝项不请求附件。"""
import unittest
from types import SimpleNamespace

from tests.support import workspace_temp_dir
from tests.test_export_multi_domain import FakeNoteStore, full_note, metadata
from tests.test_incremental_export import run


class ResourceStore(FakeNoteStore):
    def __init__(self, title, keys):
        self.item = metadata("note", title, 1780000000000)
        super().__init__({"AI": [self.item]}, {})
        self.keys = keys
        self.requests = []
        self.payload = b"abc"
        self.payloads = {}

    def getNote(self, token, guid, content, data, recognition, alternate):
        self.requests.append("all" if data else "body")
        item = full_note(self.item, "<en-note>hello</en-note>")
        item.resources = [
            SimpleNamespace(guid=k, mime="image/png", data=SimpleNamespace(
                size=len(self.payloads[k]) if k in self.payloads else 3,
                bodyHash=bytes.fromhex(k * 32),
                body=self.payloads.get(k, self.payload) if data else None,
            )) for k in self.keys
        ]
        return item

    def getResourceData(self, token, guid):
        self.requests.append(guid)
        return self.payloads.get(guid, self.payload)


class AttachmentTests(unittest.TestCase):
    def test_rejected_never_requests_resources(self):
        with workspace_temp_dir() as vault:
            store = ResourceStore("training", "ab")
            report = run(vault, store)
            self.assertTrue(report["ok"])
            self.assertEqual(store.requests, ["body"])

    def test_batch_then_partial_and_corruption(self):
        with workspace_temp_dir() as vault:
            store = ResourceStore("AI", "ab")
            self.assertTrue(run(vault, store)["ok"])
            self.assertEqual(store.requests, ["body", "all"])
            store.keys = "abc"
            store.item.updated += 1000
            report = run(vault, store)
            self.assertTrue(report["ok"])
            self.assertEqual(report["resources"]["reused"], 2)
            self.assertEqual(store.requests[-2:], ["body", "c"])
            next(vault.rglob("a" * 32 + ".png")).write_bytes(b"bad")
            store.item.updated += 1000
            self.assertTrue(run(vault, store)["ok"])
            self.assertEqual(store.requests[-2:], ["body", "a"])

    def test_short_resource_does_not_publish_markdown(self):
        with workspace_temp_dir() as vault:
            store = ResourceStore("AI", "a")
            store.payload = b"x"
            with self.assertRaisesRegex(ValueError, "长度"):
                run(vault, store)
            self.assertFalse(list(vault.rglob("AI.md")))

    def test_shared_small_resource_does_not_force_individual_downloads(self):
        with workspace_temp_dir() as vault:
            store = ResourceStore("AI", "a")
            self.assertTrue(run(vault, store)["ok"])
            store.keys = "abc"
            store.item.updated += 1000
            report = run(vault, store)
            self.assertTrue(report["ok"])
            self.assertEqual(store.requests[-2:], ["body", "all"])
            self.assertEqual(report["resources"]["reused"], 1)
            self.assertEqual(report["resources"]["downloaded"], 2)
            self.assertEqual(report["resources"]["downloaded_bytes"], 9)

    def test_large_cached_resource_keeps_missing_downloads_individual(self):
        with workspace_temp_dir() as vault:
            store = ResourceStore("AI", "a")
            store.payloads["a"] = b"x" * 100
            self.assertTrue(run(vault, store)["ok"])
            store.keys = "abc"
            store.item.updated += 1000
            report = run(vault, store)
            self.assertTrue(report["ok"])
            self.assertEqual(store.requests[-3:], ["body", "b", "c"])
            self.assertEqual(report["resources"]["reused"], 1)
            self.assertEqual(report["resources"]["downloaded_bytes"], 6)
