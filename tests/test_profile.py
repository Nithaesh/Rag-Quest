"""Synthetic unit tests for core.structured.profile (Division 1)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core.structured.profile import (
    generate_markdown_summary,
    profile_dataset,
    write_profile_outputs,
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _create_synthetic_sqlite(db_path: Path) -> None:
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    cur.execute(
        """
        CREATE TABLE users (
            user_id TEXT PRIMARY KEY,
            display_name TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE memberships (
            org_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            role TEXT NOT NULL,
            PRIMARY KEY (org_id, user_id)
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE audit_notes (
            note_id TEXT,
            note_text TEXT
        )
        """
    )
    cur.execute(
        "INSERT INTO users (user_id, display_name, created_at) VALUES (?, ?, ?)",
        ("U-1", "Synthetic User Alpha", "2026-07-01T00:00:00Z"),
    )
    cur.execute(
        "INSERT INTO memberships (org_id, user_id, role) VALUES (?, ?, ?)",
        ("ORG-1", "U-1", "member"),
    )
    cur.executemany(
        "INSERT INTO audit_notes (note_id, note_text) VALUES (?, ?)",
        [("N-1", "secret_synthetic_body_token_999"), ("N-1", "duplicate note id")],
    )
    conn.commit()
    conn.close()


class TestDatasetProfiler(unittest.TestCase):
    """Verify Division 1 profiler against synthetic edge cases."""

    def test_missing_dataset_root_raises(self) -> None:
        missing = Path(tempfile.gettempdir()) / "definitely_missing_mwi_root_12345"
        with self.assertRaises(FileNotFoundError):
            profile_dataset(missing)

    def test_missing_expected_directories_and_empty_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "logs").mkdir()
            (root / "empty_subdir").mkdir()
            profile = profile_dataset(root)
            missing = profile["summary"]["missing_expected_categories"]
            self.assertEqual(missing, ["database", "documents", "emails", "slack"])
            self.assertTrue(any("empty_subdir" in w for w in profile["warnings"]))

    def test_empty_file_and_unknown_extension(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "empty.log").write_bytes(b"")
            (root / "mystery.xyz").write_text("hello unknown format\n", encoding="utf-8")
            profile = profile_dataset(root)
            self.assertEqual(profile["summary"]["empty_files"], ["empty.log"])
            self.assertEqual(profile["summary"]["unknown_format_files"], ["mystery.xyz"])
            inv = {item["relative_path"]: item for item in profile["inventory"]}
            self.assertEqual(inv["empty.log"]["detected_format"], "empty")
            self.assertEqual(inv["mystery.xyz"]["detected_format"], "unknown_text")

    def test_unreadable_file_handled_without_stopping(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad_file = root / "locked.json"
            bad_file.write_text('{"a": 1}', encoding="utf-8")
            good_file = root / "ok.json"
            good_file.write_text('[{"id": "1"}]', encoding="utf-8")

            orig_open = Path.open

            def fake_open(self_path: Path, *args, **kwargs):
                if self_path.name == "locked.json":
                    raise PermissionError("Simulated permission denied")
                return orig_open(self_path, *args, **kwargs)

            with mock.patch.object(Path, "open", fake_open):
                profile = profile_dataset(root)

            self.assertIn("locked.json", profile["summary"]["unreadable_files"])
            self.assertEqual(len(profile["structured_files"]), 1)
            self.assertEqual(profile["structured_files"][0]["relative_path"], "ok.json")

    def test_malformed_json_jsonl_and_json_array(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "broken.json").write_text("{bad json", encoding="utf-8")
            (root / "events.json").write_text(
                '{"id": "1", "ts": "2026-07-01T00:00:00Z"}\n'
                '{"id": "2", "ts": "2026-07-01T01:00:00Z"}\n',
                encoding="utf-8",
            )
            (root / "items.json").write_text(
                '[{"item_id": "A"}, {"item_id": "B"}]', encoding="utf-8"
            )
            profile = profile_dataset(root)
            inv = {i["relative_path"]: i for i in profile["inventory"]}
            self.assertEqual(inv["broken.json"]["detected_format"], "malformed_json")
            self.assertFalse(inv["broken.json"]["parseable"])
            self.assertEqual(inv["events.json"]["detected_format"], "jsonl")
            self.assertEqual(inv["items.json"]["detected_format"], "json_array")
            # Malformed JSON did not stop valid files from being profiled
            profiled_paths = {s["relative_path"] for s in profile["structured_files"]}
            self.assertEqual(profiled_paths, {"events.json", "items.json"})

    def test_sqlite_multiple_tables_no_pk_composite_pk_and_duplicates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "database").mkdir()
            db_path = root / "database" / "synthetic.db"
            _create_synthetic_sqlite(db_path)

            profile = profile_dataset(root)
            self.assertEqual(len(profile["sqlite_databases"]), 1)
            db = profile["sqlite_databases"][0]
            self.assertTrue(db["readable"])
            self.assertEqual(db["table_count"], 3)

            tables = {t["name"]: t for t in db["tables"]}
            self.assertEqual(tables["users"]["primary_key"], ["user_id"])
            self.assertFalse(tables["users"]["is_composite_primary_key"])

            self.assertEqual(tables["memberships"]["primary_key"], ["org_id", "user_id"])
            self.assertTrue(tables["memberships"]["is_composite_primary_key"])

            self.assertFalse(tables["audit_notes"]["has_primary_key"])
            self.assertEqual(tables["audit_notes"]["primary_key"], [])
            self.assertEqual(tables["audit_notes"]["candidate_key_duplicates"], {"note_id": 1})

    def test_sqlite_nullable_pk_duplicates_and_corrupt_file_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "database").mkdir()
            (root / "logs").mkdir()

            db_path = root / "database" / "nullable_pk.db"
            conn = sqlite3.connect(db_path)
            conn.execute("CREATE TABLE nullable_pk (k TEXT PRIMARY KEY, val TEXT)")
            conn.execute("INSERT INTO nullable_pk (k, val) VALUES (NULL, 'a'), (NULL, 'b')")
            conn.commit()
            conn.close()

            # Corrupt PDF and malformed CSV alongside valid CSV
            (root / "bad.pdf").write_bytes(b"NOT_A_PDF_HEADER")
            (root / "logs" / "good.csv").write_text(
                "timestamp_utc,event\n2026-07-01T00:00:00Z,OK\n", encoding="utf-8"
            )

            profile = profile_dataset(root)
            db = profile["sqlite_databases"][0]
            self.assertEqual(db["tables"][0]["duplicate_pk_count"], 1)
            self.assertTrue(any("duplicate/null primary key" in w for w in profile["warnings"]))
            inv = {i["relative_path"]: i for i in profile["inventory"]}
            self.assertEqual(inv["bad.pdf"]["detected_format"], "malformed_pdf")
            self.assertEqual(len(profile["structured_files"]), 1)
            self.assertEqual(profile["structured_files"][0]["relative_path"], "logs/good.csv")

    def test_paths_with_spaces_source_unchanged_and_no_sensitive_values_in_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "dir with spaces" / "dataset root"
            (root / "database").mkdir(parents=True)
            (root / "emails").mkdir(parents=True)
            (root / "logs").mkdir(parents=True)

            db_path = root / "database" / "space test.db"
            _create_synthetic_sqlite(db_path)

            email_file = root / "emails" / "emails.json"
            email_file.write_text(
                json.dumps(
                    [
                        {
                            "email_id": "EM-9001",
                            "sender": "sensitive.person@example.invalid",
                            "subject": "CONFIDENTIAL_SUBJECT_XYZ",
                            "body": "SENSITIVE_BODY_PAYLOAD_ABC123",
                            "timestamp_utc": "2026-07-02T09:00:00Z",
                        }
                    ]
                ),
                encoding="utf-8",
            )
            log_file = root / "logs" / "sample.log"
            log_file.write_text(
                "2026-07-01T00:00:00Z [AUTH] emp_id=EMP-999 ip=203.0.113.42 status=SUCCESS\n",
                encoding="utf-8",
            )

            before_hashes = {
                p: _sha256(p) for p in [db_path, email_file, log_file]
            }

            profile = profile_dataset(root)
            out_dir = Path(tmp) / "profile out"
            json_path, md_path = write_profile_outputs(profile, out_dir)

            after_hashes = {
                p: _sha256(p) for p in [db_path, email_file, log_file]
            }
            self.assertEqual(before_hashes, after_hashes)

            json_text = json_path.read_text(encoding="utf-8")
            md_text = md_path.read_text(encoding="utf-8")
            summary_direct = generate_markdown_summary(profile)
            self.assertEqual(md_text, summary_direct)

            for sensitive in (
                "sensitive.person@example.invalid",
                "CONFIDENTIAL_SUBJECT_XYZ",
                "SENSITIVE_BODY_PAYLOAD_ABC123",
                "203.0.113.42",
                "EMP-999",
                "secret_synthetic_body_token_999",
                "Synthetic User Alpha",
            ):
                self.assertNotIn(sensitive, json_text)
                self.assertNotIn(sensitive, md_text)

    def test_dataset_root_label_sanitized_and_deterministic(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "custom_ds_root"
            (root / "logs").mkdir(parents=True)
            (root / "logs" / "a.log").write_text(
                "2026-07-01T00:00:00Z [INFO] msg=ok\n", encoding="utf-8"
            )
            p1 = profile_dataset(root)
            p2 = profile_dataset(root)
            self.assertEqual(p1["dataset_root"], "custom_ds_root")
            self.assertNotIn(str(Path(tmp)), p1["dataset_root"])
            p1_cmp = {k: v for k, v in p1.items() if k != "generated_at_utc"}
            p2_cmp = {k: v for k, v in p2.items() if k != "generated_at_utc"}
            self.assertEqual(p1_cmp, p2_cmp)

    def test_incomplete_and_invalid_timestamps_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "slack").mkdir()
            (root / "logs").mkdir()
            (root / "slack" / "messages.json").write_text(
                json.dumps(
                    [
                        {"message_id": "SL-1", "timestamp_utc": "2026-07-01T00:00:00Z", "thread_ts": None},
                        {"message_id": "SL-2", "timestamp_utc": "bad-ts", "thread_ts": "2026-07-01T00:01:00Z"},
                    ]
                ),
                encoding="utf-8",
            )
            (root / "logs" / "events.csv").write_text(
                "timestamp_utc,val\n2026-07-01T00:00:00Z,1\n,2\nnot-iso,3\n",
                encoding="utf-8",
            )
            (root / "logs" / "mixed.log").write_text(
                "2026-07-01T00:00:00Z [INFO] k=1\nplain line without timestamp\n",
                encoding="utf-8",
            )
            profile = profile_dataset(root)
            by_path = {s["relative_path"]: s for s in profile["structured_files"]}
            msg_ts = by_path["slack/messages.json"]["timestamp_ranges"]
            self.assertEqual(msg_ts["thread_ts"]["missing_or_null_count"], 1)
            self.assertEqual(msg_ts["timestamp_utc"]["invalid_format_count"], 1)

            csv_ts = by_path["logs/events.csv"]["timestamp_ranges"]["timestamp_utc"]
            self.assertEqual(csv_ts["missing_or_null_count"], 1)
            self.assertEqual(csv_ts["invalid_format_count"], 1)

            self.assertTrue(any("thread_ts" in w for w in profile["warnings"]))
            self.assertTrue(any("lack a leading ISO-8601 UTC timestamp" in w for w in profile["warnings"]))

    def test_sqlite_single_null_pk_and_partial_bad_timestamp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "database").mkdir()
            db_path = root / "database" / "edge.db"
            conn = sqlite3.connect(db_path)
            conn.execute("CREATE TABLE single_null_pk (k TEXT PRIMARY KEY, created_at TEXT)")
            conn.execute("INSERT INTO single_null_pk (k, created_at) VALUES (NULL, '2026-07-01T00:00:00Z')")
            conn.execute("INSERT INTO single_null_pk (k, created_at) VALUES ('K-2', 'bad-date')")
            conn.commit()
            conn.close()

            profile = profile_dataset(root)
            db = profile["sqlite_databases"][0]
            self.assertTrue(db["integrity_check_ok"])
            tbl = db["tables"][0]
            self.assertEqual(tbl["pk_null_count"], 1)
            self.assertFalse(tbl["datetime_candidates"][0]["iso_like"])
            self.assertEqual(tbl["datetime_candidates"][0]["invalid_iso_count"], 1)
            self.assertTrue(any("NULL primary key" in w for w in profile["warnings"]))
            self.assertTrue(any("non-ISO timestamp value" in w for w in profile["warnings"]))

    def test_unexpected_encoding_in_json_and_log_isolated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "logs").mkdir()
            (root / "logs" / "bad_json.json").write_bytes(b'{"a": "\xff\xfe"}')
            (root / "logs" / "bad_log.log").write_bytes(b"2026-07-01T00:00:00Z \xff\xfe\n")
            (root / "logs" / "ok.log").write_text("2026-07-01T00:00:00Z [INFO] k=1\n", encoding="utf-8")

            profile = profile_dataset(root)
            inv = {i["relative_path"]: i for i in profile["inventory"]}
            self.assertEqual(inv["logs/bad_json.json"]["detected_format"], "encoding_error_json")
            self.assertTrue(inv["logs/bad_json.json"]["readable"])
            self.assertFalse(inv["logs/bad_json.json"]["parseable"])
            self.assertEqual(inv["logs/bad_log.log"]["detected_format"], "encoding_error_text")
            self.assertEqual(len(profile["structured_files"]), 1)
            self.assertEqual(profile["structured_files"][0]["relative_path"], "logs/ok.log")


if __name__ == "__main__":
    unittest.main()
