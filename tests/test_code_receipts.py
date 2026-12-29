"""Bounded RPC event tests; no PI process or model is started."""
from __future__ import annotations

import sys
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import laap_dive_code as C


class FakeProc:
    def poll(self):
        return None


class ReceiptTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.journal = Path(self.tmp.name) / "code.sqlite3"
        self.engine = C.CodeEngine(journal_path=self.journal)
        self.engine.proc = FakeProc()
        self.sent = []
        self.events = []
        def send(event):
            self.sent.append(event)
            return True
        self.engine._send = send
        self.old_hook = C._HOOK
        C.set_hook(self.events.append)
        self.addCleanup(C.set_hook, self.old_hook)

    def submit(self):
        return self.engine.submit("Modify a temporary project")["id"]

    def settle(self):
        self.engine._on_event({"type":"agent_settled"})

    def test_text_only_is_not_completed(self):
        jid = self.submit()
        self.engine._on_event({"type":"message_update","assistantMessageEvent":{"type":"text_delta","delta":"Done!"}})
        self.settle()
        self.assertEqual(self.engine.snapshot(jid)["state"], "partial")
        self.assertIn("待核验", self.engine.summary(self.engine.jobs[jid]))
        self.assertEqual(self.events[-1]["status"], "partial")

    def test_successful_tool_only_is_also_unverified(self):
        jid = self.submit()
        self.engine._on_event({"type":"tool_execution_start","toolName":"read","toolCallId":"a"})
        self.engine._on_event({"type":"tool_execution_end","toolName":"read","toolCallId":"a","isError":False})
        self.settle()
        self.assertEqual(self.engine.snapshot(jid)["state"], "partial")

    def test_cancel_does_not_release_slot_until_settled(self):
        jid = self.submit()
        self.engine.abort()
        self.assertEqual(self.engine.snapshot(jid)["state"], "cancelling")
        self.assertIn("error", self.engine.submit("Another task"))
        self.engine._on_event({"type":"message_update","assistantMessageEvent":{"type":"text_delta","delta":"old"}})
        self.settle()
        self.assertEqual(self.engine.snapshot(jid)["state"], "aborted")
        newer = self.engine.submit("Another task")["id"]
        self.assertNotEqual(jid, newer)
        self.assertEqual(self.engine.snapshot(newer)["text"], "")

    def test_parallel_same_name_tools_keep_call_identity(self):
        jid = self.submit()
        for cid in ("a", "b"):
            self.engine._on_event({"type":"tool_execution_start","toolName":"read","toolCallId":cid})
        self.engine._on_event({"type":"tool_execution_end","toolName":"read","toolCallId":"a","isError":False})
        self.engine._on_event({"type":"tool_execution_end","toolName":"read","toolCallId":"b","isError":True})
        self.assertEqual([t["ok"] for t in self.engine.jobs[jid]["tools"]], [True, False])

    def test_failed_send_does_not_return_started_id(self):
        class BrokenPipe:
            def write(self, data):
                raise OSError("injected broken pipe")
        self.engine.proc.stdin = BrokenPipe()
        self.engine._send = C.CodeEngine._send.__get__(self.engine, C.CodeEngine)
        self.assertIn("error", self.engine.submit("Write a test"))
        self.assertIsNone(self.engine.cur)
        self.assertFalse(self.engine._accepting)
        self.assertEqual(self.events[-1]["status"], "failed")

    def test_retired_reader_cannot_settle_new_job(self):
        class RetiredProc:
            stdout = ['{"type":"agent_settled"}']
        jid = self.submit()
        self.engine._read_stdout(RetiredProc())
        self.assertEqual(self.engine.snapshot(jid)["state"], "running")
        self.assertEqual(self.events, [])

    def test_tool_api_does_not_call_unverified_or_cancelling_done(self):
        import laap_dive_tools as T
        jid = self.submit()
        self.engine.abort()
        with patch.object(C, "engine", return_value=self.engine):
            self.assertIn("取消", T.code_status(jid))
            self.assertIn("等待", T.code_stop())
            self.settle()
            jid = self.submit()
            self.engine._on_event({"type":"message_update","assistantMessageEvent":{"type":"text_delta","delta":"Done!"}})
            self.settle()
            self.assertIn("待核验", T.code_status(jid))

    def test_terminal_receipt_survives_new_engine_without_replay(self):
        jid = self.submit()
        self.engine._on_event({"type":"message_update","assistantMessageEvent":{"type":"text_delta","delta":"secret synthetic prompt"}})
        self.settle()
        reopened = C.CodeEngine(journal_path=self.journal)
        restored = reopened.snapshot(jid)
        self.assertEqual(restored["state"], "partial")
        self.assertTrue(restored["receipt_persisted"])
        self.assertFalse(restored["verified"])
        self.assertIsNone(reopened.proc)
        self.assertEqual(reopened.jobs, {})
        self.assertNotIn("text", restored)
        self.assertNotIn("prompt", restored)
        self.assertNotIn(b"secret synthetic prompt", self.journal.read_bytes())

    def test_fresh_process_can_read_receipt_by_id(self):
        jid = self.submit()
        self.engine._on_event({"type":"message_update","assistantMessageEvent":{"type":"text_delta","delta":"Done!"}})
        self.settle()
        script = ("import json,sys; from pathlib import Path; import laap_dive_code as C;"
                  "e=C.CodeEngine(journal_path=Path(sys.argv[1]));"
                  "print(json.dumps({'receipt':e.snapshot(sys.argv[2]), 'running':e.alive()}))")
        app = Path(__file__).resolve().parents[1] / "app"
        result = subprocess.run([sys.executable, "-c", script, str(self.journal), jid],
                                env={**os.environ, "PYTHONPATH": str(app),
                                     "LAAP_DIVE_STATE_DIR": self.tmp.name},
                                text=True, capture_output=True, timeout=10, check=True)
        got = json.loads(result.stdout)
        self.assertEqual(got["receipt"]["id"], jid)
        self.assertEqual(got["receipt"]["state"], "partial")
        self.assertFalse(got["running"])

    def test_receipt_committed_before_rpc_prompt(self):
        def send(ev):
            seen = C.CodeEngine(journal_path=self.journal).snapshot(ev["id"])
            self.assertEqual(seen["state"], "unconfirmed")
            self.assertTrue(seen["receipt_persisted"])
            return True
        self.engine._send = send
        self.submit()

    def test_unsettled_receipt_is_unconfirmed_not_replayed(self):
        jid = self.submit()
        reopened = C.CodeEngine(journal_path=self.journal)
        self.assertEqual(reopened.snapshot(jid)["state"], "unconfirmed")
        self.assertEqual(reopened.snapshot(jid)["prior_state"], "running")
        self.assertFalse(reopened.receipts.update(self.engine.jobs[jid]))
        self.engine.abort()
        self.assertEqual(reopened.snapshot(jid)["prior_state"], "cancelling")
        self.settle()
        self.assertEqual(reopened.snapshot(jid)["state"], "aborted")
        self.assertIsNone(reopened.proc)

    def test_unwritable_receipt_store_prevents_prompt_dispatch(self):
        with patch.object(self.engine.receipts, "create", return_value=False):
            self.assertIn("error", self.engine.submit("Write a fixture"))
        self.assertEqual(self.sent, [])
        self.assertIsNone(self.engine.cur)

    def test_terminal_write_failure_preserves_uncertainty(self):
        jid = self.submit()
        self.engine._on_event({"type":"message_update","assistantMessageEvent":{"type":"text_delta","delta":"Done!"}})
        with patch.object(self.engine.receipts, "update", return_value=False):
            self.settle()
        self.assertEqual(self.engine.snapshot(jid)["state"], "unconfirmed")
        self.assertFalse(self.engine.snapshot(jid)["receipt_persisted"])
        reopened = C.CodeEngine(journal_path=self.journal)
        self.assertEqual(reopened.snapshot(jid)["state"], "unconfirmed")

    def test_actual_status_tool_reads_historical_receipt(self):
        import laap_dive_tools as T
        jid = self.submit()
        self.engine._on_event({"type":"message_update","assistantMessageEvent":{"type":"text_delta","delta":"Done!"}})
        self.settle()
        reopened = C.CodeEngine(journal_path=self.journal)
        with patch.object(C, "engine", return_value=reopened):
            out = T.code_status(jid)
        self.assertIn("历史回执", out)
        self.assertIn("待核验", out)
        self.assertIsNone(reopened.proc)

    def test_rpc_rejection_sends_a_terminal_receipt(self):
        jid = self.submit()
        self.engine._on_event({"type":"response","id":jid,"success":False,"error":"rejected"})
        self.assertEqual(self.engine.snapshot(jid)["state"], "failed")
        self.assertIsNone(self.engine.cur)
        self.assertEqual(self.events[-1]["status"], "failed")
        self.settle()
        self.assertEqual(len(self.events), 1)


if __name__ == "__main__":
    unittest.main()
