"""验证只读传输容错及账户写入边界。"""
import unittest
from unittest.mock import patch

from scripts import runtime


class ReadRetryTests(unittest.TestCase):
    def test_transport_short_read_fails(self):
        transport = runtime._CheckedTransport("https://example.invalid/")
        with patch.object(transport, "read", return_value=b"ab"):
            with self.assertRaises(EOFError):
                transport.readAll(3)

    @patch("scripts.runtime.time.sleep")
    def test_reconnect_and_keep_timeout(self, sleep):
        with patch.object(runtime.NoteStore.Client, "recv_getNote",
                          side_effect=[ConnectionResetError(), EOFError(), "ok"]), \
                patch.object(runtime.NoteStore.Client, "send_getNote"):
            client = runtime.create_note_store("https://example.invalid/", "test", 15000)
            first = client._iprot
            self.assertEqual(client.getNote("test", "a", True, True, False, False), "ok")
            self.assertIsNot(first, client._iprot)
            self.assertIs(client._iprot, client._oprot)
            self.assertEqual(client._iprot.trans._THttpClient__timeout, 15)
            self.assertEqual([c.args[0] for c in sleep.call_args_list], [1, 2])

    @patch("scripts.runtime.time.sleep")
    def test_bounded_and_never_retry_mutations(self, sleep):
        client = runtime.create_note_store("https://example.invalid/")
        with patch.object(client, "send_listTags", side_effect=TimeoutError()) as read:
            with self.assertRaises(TimeoutError):
                client.listTags("test")
            self.assertEqual(read.call_count, 5)
        with patch.object(client, "send_deleteNote", side_effect=TimeoutError()) as write:
            with self.assertRaises(TimeoutError):
                client.deleteNote("test", "guid")
            write.assert_called_once()
        with patch.object(client, "send_listTags", side_effect=ValueError()) as invalid:
            with self.assertRaises(ValueError):
                client.listTags("test")
            invalid.assert_called_once()
        self.assertEqual(sleep.call_count, 4)
