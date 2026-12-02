"""Tests for Division 2 Email and Slack structured loaders."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from core.structured.comms_loader import load_emails, load_slack

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATASET_ROOT = PROJECT_ROOT / "data" / "raw" / "mwi_dataset"


class TestCommsLoader(unittest.TestCase):
    """Verify Email and Slack loaders preserve IDs, timestamps, and missing-thread semantics."""

    def test_real_dataset_emails_and_slack_loading(self) -> None:
        if not DATASET_ROOT.is_dir():
            self.skipTest("Official MWI dataset directory not present")

        em_result = load_emails(DATASET_ROOT / "emails", dataset_root=DATASET_ROOT)
        em_summary = em_result["summary"]
        self.assertEqual(em_summary["record_count"], 200)
        self.assertEqual(em_summary["unique_email_ids"], 200)
        self.assertEqual(em_summary["duplicate_email_ids"], [])
        self.assertEqual(em_summary["distinct_threads"], 40)
        self.assertEqual(em_summary["emails_with_attachments"], 2)
        self.assertEqual(em_summary["missing_attachment_files"], [])
        self.assertEqual(em_result["emails"][0].citation_locator, f"[EMAIL: {em_result['emails'][0].email_id}]")

        sl_result = load_slack(DATASET_ROOT / "slack", dataset_root=DATASET_ROOT)
        sl_summary = sl_result["summary"]
        self.assertEqual(sl_summary["channel_count"], 7)
        self.assertEqual(sl_summary["user_count"], 60)
        self.assertEqual(sl_summary["users_with_emp_id"], 60)
        self.assertEqual(sl_summary["message_count"], 650)
        self.assertEqual(sl_summary["unique_message_ids"], 650)
        self.assertEqual(sl_summary["duplicate_message_ids"], [])
        self.assertEqual(sl_summary["unmatched_channel_messages"], [])
        self.assertEqual(sl_summary["unmatched_user_messages"], [])
        self.assertEqual(sl_summary["emp_id_mismatch_messages"], [])
        self.assertEqual(sl_summary["thread_ts_statuses"], {"missing": 8, "valid_utc": 642})
        self.assertEqual(len(sl_summary["missing_thread_ts_message_ids"]), 8)

        missing_msgs = [m for m in sl_result["messages"] if m.thread_ts_status == "missing"]
        self.assertEqual(len(missing_msgs), 8)
        for msg in missing_msgs:
            self.assertIsNone(msg.thread_ts_utc)
            self.assertFalse(msg.is_thread_reply)

    def test_synthetic_comms_optional_fields_and_edge_cases(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            em_dir = root / "emails"
            (em_dir / "attachments").mkdir(parents=True)
            (em_dir / "attachments" / "present.txt").write_text("ok", encoding="utf-8")
            (em_dir / "emails.json").write_text(
                json.dumps(
                    [
                        {
                            "email_id": "EM-1",
                            "sender": "a@example.invalid",
                            "recipients": ["b@example.invalid"],
                            "timestamp_utc": "2026-07-02T14:30:00+05:30",
                            "attachments": ["present.txt", "missing.txt", "../../escape.txt"],
                        },
                        {
                            "email_id": "EM-1",
                            "sender": "a@example.invalid",
                            "recipients": None,
                            "timestamp_utc": "invalid-ts",
                        },
                    ]
                ),
                encoding="utf-8",
            )
            em_res = load_emails(em_dir, dataset_root=root)
            self.assertEqual(em_res["summary"]["duplicate_email_ids"], ["EM-1"])
            self.assertEqual(em_res["summary"]["missing_attachment_files"], ["../../escape.txt", "missing.txt"])
            self.assertEqual(em_res["emails"][0].attachments[2].relative_path, "<unsafe_path>:../../escape.txt")
            self.assertFalse(em_res["emails"][0].attachments[2].exists)
            self.assertEqual(em_res["emails"][0].timestamp_utc, "2026-07-02T09:00:00Z")
            self.assertEqual(em_res["emails"][0].cc, [])
            self.assertIsNone(em_res["emails"][1].timestamp_utc)
            self.assertEqual(em_res["emails"][1].timestamp_status, "invalid")

            sl_dir = root / "slack"
            sl_dir.mkdir(parents=True)
            (sl_dir / "channels.json").write_text(
                json.dumps([{"channel_id": "CH-1", "name": "general", "created_at": "2026-07-01T00:00:00Z"}]),
                encoding="utf-8",
            )
            (sl_dir / "users.json").write_text(
                json.dumps([{"user_id": "U-1", "emp_id": "EMP-1", "name": "Alice"}]),
                encoding="utf-8",
            )
            (sl_dir / "messages.json").write_text(
                json.dumps(
                    [
                        {
                            "message_id": "SL-1",
                            "channel_id": "CH-1",
                            "user_id": "U-1",
                            "emp_id": "EMP-WRONG",
                            "timestamp_utc": "not-a-ts",
                            "thread_ts": None,
                            "is_thread_reply": False,
                            "text": "hello",
                        },
                        {
                            "message_id": "SL-2",
                            "channel_id": "CH-MISSING",
                            "user_id": "U-MISSING",
                            "emp_id": "EMP-2",
                            "timestamp_utc": "2026-07-02T05:30:00+05:30",
                            "thread_ts": "2026-07-02T00:00:00Z",
                            "is_thread_reply": True,
                            "text": "reply",
                        },
                    ]
                ),
                encoding="utf-8",
            )
            sl_res = load_slack(sl_dir, dataset_root=root)
            s = sl_res["summary"]
            self.assertEqual(s["emp_id_mismatch_messages"], ["SL-1"])
            self.assertEqual(s["unmatched_channel_messages"], ["SL-2"])
            self.assertEqual(s["unmatched_user_messages"], ["SL-2"])
            self.assertEqual(sl_res["messages"][0].thread_ts_status, "missing")
            self.assertEqual(sl_res["messages"][1].timestamp_utc, "2026-07-02T00:00:00Z")

    def test_exhaustive_div2_comms_bom_nul_traversal_and_malformed_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            em_dir = root / "emails"
            (em_dir / "attachments").mkdir(parents=True)
            # BOM-prefixed emails.json + absolute/backslash/NUL attachment traversal vectors
            (em_dir / "emails.json").write_bytes(
                b"\xef\xbb\xbf"
                + json.dumps(
                    [
                        {
                            "email_id": "EM-901",
                            "sender": "sec@example.invalid",
                            "attachments": [
                                "..\\..\\windows\\win.ini",
                                "/etc/passwd",
                                "bad\x00file.txt",
                            ],
                            "timestamp_utc": "2026-07-02T09:00:00Z",
                        }
                    ]
                ).encode("utf-8")
            )
            em_res = load_emails(em_dir, dataset_root=root)
            self.assertEqual(em_res["summary"]["record_count"], 1)
            atts = em_res["emails"][0].attachments
            self.assertTrue(all(not a.exists for a in atts))
            self.assertTrue(all(a.relative_path.startswith("<unsafe_path>:") for a in atts))

            # Malformed email shapes
            (em_dir / "emails.json").write_text('{"not": "a list"}', encoding="utf-8")
            with self.assertRaises(ValueError):
                load_emails(em_dir)
            (em_dir / "emails.json").write_text('[{"sender": "no_id@x"}]', encoding="utf-8")
            with self.assertRaises(ValueError):
                load_emails(em_dir)

            # BOM-prefixed empty Slack arrays
            sl_dir = root / "slack"
            sl_dir.mkdir(parents=True)
            for fname in ("channels.json", "users.json", "messages.json"):
                (sl_dir / fname).write_bytes(b"\xef\xbb\xbf" + b"[]")
            sl_empty = load_slack(sl_dir, dataset_root=root)
            self.assertEqual(sl_empty["summary"]["message_count"], 0)
            with self.assertRaises(FileNotFoundError):
                load_slack(root / "missing_slack")


if __name__ == "__main__":
    unittest.main()
