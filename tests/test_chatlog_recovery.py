"""Deterministic SQLite ledger regressions with an isolated temporary home."""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
import laap_dive_chatlog as CL


class ChatlogRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.db = self.home / "ledger.sqlite3"
        self.log = self.home / "chat-log.jsonl"
        self._patch = patch.multiple(CL, DB_FILE=self.db, LOG_FILE=self.log, _DB_READY=False)
        self._patch.start()
        self.addCleanup(self._patch.stop)

    def _legacy(self, row):
        with self.log.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")

    def test_primary_failure_is_not_acknowledged(self):
        with patch.object(CL, "_conn", side_effect=sqlite3.OperationalError("injected")):
            self.assertEqual(CL.record("user", "not committed"), {})
        self.assertFalse(self.log.exists())
        self.assertEqual(CL.load_all(), [])

    def test_insert_error_after_initialization_preserves_committed_history(self):
        first = CL.record("user", "previous committed")
        self.assertTrue(first)
        self.assertTrue(CL._DB_READY)
        with patch.object(CL, "_conn", side_effect=sqlite3.OperationalError("injected")):
            self.assertEqual(CL.record("user", "failed insert"), {})
        self.assertEqual([r["id"] for r in CL.load_all()], [first["id"]])
        self.assertEqual(len(self.log.read_text(encoding="utf-8").splitlines()), 1)

    def test_nonempty_database_reconciles_existing_backup_once(self):
        first = CL.record("user", "first")
        historical = dict(first, id="c_legacy_missing", text="legacy missing", ts=first["ts"] + 1)
        self._legacy(historical)
        self._legacy(historical)
        self._legacy(dict(historical, id="bad-ts", ts="invalid"))
        with self.log.open("a", encoding="utf-8") as f:
            f.write("{malformed}\n")
        # Same ID with different content must not overwrite SQLite authority.
        self._legacy(dict(first, text="stale duplicate"))
        CL._DB_READY = False
        self.assertEqual([r["text"] for r in CL.load_all()], ["first", "legacy missing"])
        CL._DB_READY = False
        self.assertEqual([r["id"] for r in CL.load_all()], [first["id"], historical["id"]])

    def test_backup_failure_does_not_hide_committed_primary(self):
        self.log.mkdir()
        # No readable legacy backup. Primary storage still needs to work.
        rec = CL.record("user", "committed despite backup error")
        self.assertTrue(rec)
        self.assertEqual([r["id"] for r in CL.load_all()], [rec["id"]])

    def test_fresh_process_history_reads_committed_record(self):
        row = CL.record("user", "synthetic shared conversation", source="lumen")
        env = dict(os.environ, LAAP_DIVE_STATE_DIR=str(self.home),
                   LAAP_DIVE_DB=str(self.db), LAAP_DIVE_CHATLOG=str(self.log),
                   LAAP_DIALOG_DIR=str(self.home/"device"), LAAP_GATE_TOKEN="",
                   PYTHONPATH=str(APP), HOME=str(self.home), USERPROFILE=str(self.home))
        code = ("import json, laap_dive_history as H; "
                "H.vault_turns_between=lambda *args,**kwargs: []; "
                "print(json.dumps(H.day(" + repr(row["date"]) + ")))")
        result = subprocess.run([sys.executable, "-c", code], env=env,
                                text=True, capture_output=True, check=True, timeout=15)
        history = json.loads(result.stdout)
        self.assertEqual(history["count"], 1)
        self.assertEqual(history["items"][0]["id"], row["id"])


if __name__ == "__main__":
    unittest.main()
