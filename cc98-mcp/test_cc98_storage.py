"""Exercise Windows DPAPI and cross-process locking with temporary fake sessions."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import cc98_storage as store


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.local = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.local / "CC98-Codex"
        self.enterContext(patch.object(store, "_ROOT", self.root))
        self.path = self.root / "session.dpapi"
        self.sample = {"refresh_token": "synthetic-test-token-1234", "test": "模拟"}

    def test_roundtrip_and_clear(self):
        with store.locked():
            self.assertIsNone(store.load())
            store.save(self.sample)
            encrypted = self.path.read_bytes()
            self.assertNotIn(self.sample["refresh_token"].encode(), encrypted)
            self.assertEqual(store.load(), self.sample)
        with store.locked():
            store.save(self.sample)
            self.assertNotEqual(self.path.read_bytes(), encrypted)
            neighbor = self.root / "keep"
            neighbor.touch()
            store.clear()
            store.clear()
            self.assertIsNone(store.load())
            self.assertTrue(neighbor.exists())

    def test_failed_replace_preserves_previous_session(self):
        with store.locked():
            store.save(self.sample)
            with patch.object(store.os, "replace", side_effect=PermissionError):
                with self.assertRaises(PermissionError):
                    store.save({"test": "next"})
            self.assertEqual(store.load(), self.sample)
            self.assertFalse(list(self.root.glob("session-*")))

    def test_corrupt_session_fails_closed(self):
        with store.locked():
            self.path.write_bytes(b"not a DPAPI blob")
            with self.assertRaises(OSError):
                store.load()
            self.assertTrue(self.path.exists())

    def test_cross_process_lock(self):
        code = """
import cc98_storage as store
store._LOCK_TIMEOUT = 0.15
try:
    with store.locked():
        print('locked')
except TimeoutError:
    print('timed out')
"""
        def child():
            return subprocess.check_output(
                [sys.executable, "-B", "-c", code], cwd=Path(__file__).parent,
                env={**os.environ, "LOCALAPPDATA": str(self.local)},
                text=True, timeout=8,
            ).strip()
        with store.locked():
            self.assertEqual(child(), "timed out")
        self.assertEqual(child(), "locked")


if __name__ == "__main__":
    unittest.main()
