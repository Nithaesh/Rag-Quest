"""Synthetic unit tests for core.structured.profile (Division 1)."""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import sqlite3
import tempfile
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from core.structured.profile import (
    detect_file_format,
    discover_files,
    generate_markdown_summary,
    inspect_document_file,
    inspect_structured_file,
    profile_dataset,
    profile_sqlite_database,
    write_profile_outputs,
)
from scripts.profile_dataset import main as profile_cli_main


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

    def test_area_a_file_discovery_tree_duplicates_hidden_and_root_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            file_as_root = root / "not_a_dir.txt"
            file_as_root.write_text("x", encoding="utf-8")
            with self.assertRaises(NotADirectoryError):
                discover_files(file_as_root)

            ds = root / "tree_root"
            (ds / "logs" / "nested" / "deep").mkdir(parents=True)
            (ds / "other").mkdir()
            (ds / ".hidden.log").write_text("2026-07-01T00:00:00Z [AUTH] k=1\n", encoding="utf-8")
            (ds / "logs" / "dup.json").write_text('[{"id": "1"}]', encoding="utf-8")
            (ds / "other" / "dup.json").write_text('[{"id": "2"}]', encoding="utf-8")

            # Large nested tree (>220 files)
            for idx in range(220):
                sub = ds / "logs" / "nested" / f"bucket_{idx % 10}"
                sub.mkdir(parents=True, exist_ok=True)
                (sub / f"f_{idx:03d}.txt").write_text(f"line {idx}\n", encoding="utf-8")

            # Test symlink if Windows/OS privilege permits
            sym_target = ds / "sym_target.txt"
            sym_target.write_text("hello", encoding="utf-8")
            sym_created = False
            try:
                os.symlink(sym_target, ds / "sym_link.txt")
                sym_created = True
            except OSError:
                sym_created = False

            files, missing, _ = discover_files(ds)
            rel_paths = {f.relative_to(ds).as_posix() for f in files}
            self.assertIn(".hidden.log", rel_paths)
            self.assertIn("logs/dup.json", rel_paths)
            self.assertIn("other/dup.json", rel_paths)
            if sym_created:
                self.assertIn("sym_link.txt", rel_paths)
            self.assertEqual(len(missing), 4)
            expected_min = 220 + 4 + (1 if sym_created else 0)
            self.assertGreaterEqual(len(files), expected_min)

    def test_area_b_format_detection_bom_csv_edges_and_mismatches(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "documents").mkdir()
            (root / "logs").mkdir()
            (root / "database").mkdir()

            # UTF-8 BOM JSON array, JSONL, pretty JSON object, scalar, whitespace JSON
            (root / "logs" / "bom_arr.json").write_bytes(
                b"\xef\xbb\xbf" + b'[{"id": "1", "timestamp_utc": "2026-07-01T00:00:00Z"}]'
            )
            (root / "logs" / "bom_jsonl.jsonl").write_bytes(
                b"\xef\xbb\xbf" + b'{"id": "1"}\n{"id": "2"}\n'
            )
            (root / "logs" / "pretty_obj.json").write_text(
                json.dumps({"id": "OBJ-1", "created_at": "bad-ts"}, indent=2),
                encoding="utf-8",
            )
            (root / "logs" / "scalar.json").write_text("12345", encoding="utf-8")
            (root / "logs" / "ws.json").write_text("   \n\t ", encoding="utf-8")

            # CSV quoted delimiter, escaped quotes, multiline field, UTF-8 BOM header
            (root / "logs" / "complex.csv").write_bytes(
                b"\xef\xbb\xbf"
                + b'timestamp_utc,note\r\n"2026-07-01T00:00:00Z","a,b ""q""\nline2"\r\n'
            )
            # Extension/content mismatches and corrupt files
            (root / "logs" / "no_header.csv").write_text("   ,  \n1,2\n", encoding="utf-8")
            (root / "logs" / "nul_row2.csv").write_bytes(b"a,b\n1,\x002\n")
            (root / "logs" / "bad_utf8_row2.csv").write_bytes(b"a,b\n1,\xff\xfe\n")
            (root / "logs" / "json_with_csv.json").write_text("col1,col2\n1,2\n", encoding="utf-8")
            (root / "logs" / "pdf_as_txt.txt").write_bytes(b"%PDF-1.4\n%fake\n")
            (root / "logs" / "bin.dat").write_bytes(b"\x00\x01\x02\x03\xff")
            (root / "database" / "corrupt_body.db").write_bytes(b"SQLite format 3\x00" + b"\x00" * 512)

            # Valid DOCX, non-DOCX ZIP, corrupt ZIP, valid minimal PDF, valid MD
            valid_docx = root / "documents" / "ok.docx"
            with zipfile.ZipFile(valid_docx, "w") as zf:
                zf.writestr("word/document.xml", "<document><body>Hello</body></document>")
            not_docx_zip = root / "documents" / "other.docx"
            with zipfile.ZipFile(not_docx_zip, "w") as zf:
                zf.writestr("hello.txt", "not a docx")
            (root / "documents" / "bad.docx").write_bytes(b"NOT_A_ZIP")
            (root / "documents" / "ok.pdf").write_bytes(
                b"%PDF-1.4\n1 0 obj << /Type /Pages /Count 2 >> endobj\n/Font BT (Hi) Tj ET\n"
            )
            (root / "documents" / "guide.md").write_bytes(
                b"\xef\xbb\xbf" + b"# Heading 1\n## Heading 2\nBody\n"
            )

            profile = profile_dataset(root)
            inv = {i["relative_path"]: i for i in profile["inventory"]}
            self.assertEqual(inv["logs/bom_arr.json"]["detected_format"], "json_array")
            self.assertTrue(inv["logs/bom_arr.json"]["parseable"])
            self.assertEqual(inv["logs/bom_jsonl.jsonl"]["detected_format"], "jsonl")
            self.assertEqual(inv["logs/pretty_obj.json"]["detected_format"], "json_object")
            self.assertEqual(inv["logs/scalar.json"]["detected_format"], "json_scalar")
            self.assertEqual(inv["logs/ws.json"]["detected_format"], "empty")
            self.assertEqual(inv["logs/complex.csv"]["detected_format"], "csv")
            self.assertFalse(inv["logs/no_header.csv"]["parseable"])
            self.assertEqual(inv["logs/nul_row2.csv"]["detected_format"], "malformed_csv")
            self.assertEqual(inv["logs/bad_utf8_row2.csv"]["detected_format"], "encoding_error_csv")
            self.assertEqual(inv["logs/json_with_csv.json"]["detected_format"], "malformed_json")
            self.assertEqual(inv["logs/pdf_as_txt.txt"]["detected_format"], "pdf")
            self.assertEqual(inv["logs/bin.dat"]["detected_format"], "unknown_binary")
            self.assertEqual(inv["database/corrupt_body.db"]["detected_format"], "corrupt_sqlite")
            self.assertFalse(inv["database/corrupt_body.db"]["readable"])
            self.assertIn("database/corrupt_body.db", profile["summary"]["unreadable_files"])
            self.assertEqual(inv["documents/ok.docx"]["detected_format"], "docx")
            self.assertEqual(inv["documents/other.docx"]["detected_format"], "unknown_zip")
            self.assertEqual(inv["documents/bad.docx"]["detected_format"], "malformed_docx")

            sf_map = {s["relative_path"]: s for s in profile["structured_files"]}
            self.assertEqual(sf_map["logs/complex.csv"]["columns"], ["timestamp_utc", "note"])
            self.assertEqual(sf_map["logs/complex.csv"]["row_count"], 1)
            self.assertEqual(sf_map["logs/pretty_obj.json"]["top_level_keys"], ["created_at", "id"])
            self.assertEqual(
                sf_map["logs/pretty_obj.json"]["timestamp_ranges"]["created_at"]["invalid_format_count"], 1
            )

            doc_map = {d["relative_path"]: d for d in profile["documents"]}
            self.assertEqual(doc_map["documents/ok.pdf"]["page_count"], 2)
            self.assertTrue(doc_map["documents/ok.pdf"]["text_extractable_hint"])
            self.assertEqual(doc_map["documents/guide.md"]["heading_count"], 2)

            # Direct helper sanity check
            md_fmt = detect_file_format(root / "documents" / "guide.md")
            md_doc = inspect_document_file(root / "documents" / "guide.md", md_fmt, root)
            self.assertEqual(md_doc["line_count"], 3)
            self.assertEqual(
                inspect_structured_file(root / "logs" / "scalar.json", {"detected_format": "json_scalar"}, root)["detected_format"],
                "json_scalar",
            )

    def test_area_c_and_d_sqlite_fk_violations_unusual_names_large_and_relationships(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "database").mkdir()

            empty_db = root / "database" / "empty.db"
            sqlite3.connect(empty_db).close()
            empty_prof = profile_sqlite_database(empty_db, root)
            self.assertTrue(empty_prof["readable"])
            self.assertEqual(empty_prof["table_count"], 0)

            db_path = root / "database" / "rich.db"
            conn = sqlite3.connect(db_path)
            conn.execute("PRAGMA foreign_keys = OFF")
            conn.executescript(
                """
                CREATE TABLE parents (parent_id INTEGER PRIMARY KEY, name TEXT);
                INSERT INTO parents VALUES (1, 'P1'), (2, 'P2');

                CREATE TABLE comp_parents (org_id TEXT NOT NULL, unit_id TEXT NOT NULL, label TEXT, PRIMARY KEY (org_id, unit_id));
                INSERT INTO comp_parents VALUES ('O1', 'U1', 'Alpha'), ('O1', 'U2', 'Beta');

                CREATE TABLE comp_children (
                    child_id TEXT PRIMARY KEY,
                    org_id TEXT,
                    unit_id TEXT
                );
                INSERT INTO comp_children VALUES ('C1', 'O1', 'U1');

                CREATE TABLE broken_fk (
                    id INTEGER PRIMARY KEY,
                    parent_id INTEGER REFERENCES parents(parent_id)
                );
                INSERT INTO broken_fk VALUES (10, 999);

                CREATE TABLE partial_overlap (id INTEGER PRIMARY KEY, parent_id INTEGER);
                INSERT INTO partial_overlap VALUES (1, 1), (2, 999);

                CREATE TABLE zero_overlap (id INTEGER PRIMARY KEY, parent_id INTEGER);
                INSERT INTO zero_overlap VALUES (1, 888);

                CREATE TABLE all_null_fk (id INTEGER PRIMARY KEY, parent_id INTEGER);
                INSERT INTO all_null_fk VALUES (1, NULL), (2, NULL);

                CREATE TABLE type_coerce (id INTEGER PRIMARY KEY, parent_id TEXT);
                INSERT INTO type_coerce VALUES (1, '1'), (2, '2');

                CREATE TABLE "weird col" ("select" TEXT PRIMARY KEY, "has""q" INTEGER, mixed_val ANY);
                INSERT INTO "weird col" VALUES ('K1', 10, 123), ('K2', NULL, 'abc');

                CREATE TABLE empty_tbl (k TEXT PRIMARY KEY, v TEXT);

                CREATE TABLE big_events (id INTEGER PRIMARY KEY, val TEXT);
                """
            )
            conn.executemany(
                "INSERT INTO big_events (id, val) VALUES (?, ?)",
                [(i, f"v{i % 5}") for i in range(1, 2501)],
            )
            conn.commit()
            conn.close()

            prof = profile_sqlite_database(db_path, root)
            self.assertTrue(prof["integrity_check_ok"])
            self.assertEqual(prof["foreign_key_check_violations"], 1)
            self.assertTrue(any("PRAGMA foreign_key_check reported 1 violation(s)" in w for w in prof["warnings"]))

            by_tbl = {t["name"]: t for t in prof["tables"]}
            self.assertEqual(by_tbl["empty_tbl"]["row_count"], 0)
            self.assertEqual(by_tbl["big_events"]["row_count"], 2500)
            self.assertEqual(by_tbl["weird col"]["primary_key"], ["select"])
            cols_w = {c["name"]: c for c in by_tbl["weird col"]["columns"]}
            self.assertEqual(cols_w['has"q']["null_count"], 1)

            rels = prof["relationships"]
            # Zero-overlap and all-null tables MUST NOT emit candidate false positives
            self.assertFalse(any(r["from_table"] in {"zero_overlap", "all_null_fk"} for r in rels))
            # Partial overlap stays candidate
            part = [r for r in rels if r["from_table"] == "partial_overlap"][0]
            self.assertEqual(part["category"], "candidate")
            self.assertEqual((part["matched_rows"], part["non_null_rows"]), (1, 2))
            # Type mismatch stays candidate with type_compatible=False (not promoted to empirical)
            tmis = [r for r in rels if r["from_table"] == "type_coerce"][0]
            self.assertEqual(tmis["category"], "candidate")
            self.assertFalse(tmis["type_compatible"])
            # Undeclared composite relationship detected cleanly
            comp = [r for r in rels if r.get("is_composite") and r["from_table"] == "comp_children"][0]
            self.assertEqual(comp["category"], "empirical")
            self.assertEqual(comp["to_table"], "comp_parents")

    def test_area_e_timestamps_offsets_naive_date_only_calendar_invalid_and_updated_by(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "database").mkdir()
            (root / "logs").mkdir()
            db_path = root / "database" / "ts_mix.db"
            conn = sqlite3.connect(db_path)
            conn.execute("CREATE TABLE events (id TEXT PRIMARY KEY, created_at TEXT, updated_by TEXT)")
            samples = [
                ("1", "2026-07-01T10:00:00Z", "EMP-001"),
                ("2", "2026-07-01T10:00:00+05:30", "EMP-002"),  # 04:30Z -> earliest
                ("3", "2026-07-01T10:00:00-04:00", "EMP-003"),  # 14:00Z -> latest
                ("4", "2026-07-01T10:00:00", "EMP-004"),        # naive -> ambiguous!
                ("5", "2026-07-01", "EMP-005"),                 # date-only -> ambiguous granularity!
                ("6", "2026-02-30T25:99:99Z", "EMP-006"),       # invalid calendar date/time!
            ]
            conn.executemany("INSERT INTO events VALUES (?, ?, ?)", samples)
            conn.commit()
            conn.close()

            (root / "logs" / "ts.json").write_text(
                json.dumps([{"id": i, "timestamp_utc": ts} for i, ts, _ in samples]), encoding="utf-8"
            )
            (root / "logs" / "tz.log").write_text(
                "2026-07-01T10:00:00Z [INFO] a=1\n"
                "2026-07-01T10:00:00+05:30 [INFO] a=2\n"
                "2026-07-01T10:00:00 [INFO] a=3\n",
                encoding="utf-8",
            )

            profile = profile_dataset(root)
            tbl = profile["sqlite_databases"][0]["tables"][0]
            # Actor column 'updated_by' must NOT be misclassified as datetime candidate
            self.assertEqual([d["column"] for d in tbl["datetime_candidates"]], ["created_at"])
            dt = tbl["datetime_candidates"][0]
            self.assertEqual(dt["valid_iso_count"], 3)
            self.assertEqual(dt["ambiguous_naive_count"], 1)
            self.assertEqual(dt["date_only_count"], 1)
            self.assertEqual(dt["invalid_iso_count"], 1)
            self.assertEqual(dt["min"], "2026-07-01T10:00:00+05:30")
            self.assertEqual(dt["max"], "2026-07-01T10:00:00-04:00")
            self.assertEqual(dt["timezone_status"], "mixed_or_ambiguous")
            self.assertFalse(dt["iso_like"])

            sf = {s["relative_path"]: s for s in profile["structured_files"]}
            jts = sf["logs/ts.json"]["timestamp_ranges"]["timestamp_utc"]
            self.assertEqual(jts["valid_count"], 3)
            self.assertEqual(jts["ambiguous_naive_count"], 1)
            self.assertEqual(jts["date_only_count"], 1)
            self.assertEqual(jts["invalid_format_count"], 1)
            self.assertEqual(jts["min"], "2026-07-01T10:00:00+05:30")
            self.assertEqual(jts["max"], "2026-07-01T10:00:00-04:00")

            self.assertEqual(sf["logs/tz.log"]["iso_utc_prefixed_lines"], 2)
            self.assertEqual(sf["logs/tz.log"]["ambiguous_naive_lines"], 1)
            self.assertTrue(any("timezone-naive" in w for w in profile["warnings"]))
            self.assertTrue(any("date-only" in w for w in profile["warnings"]))

    def test_area_f_and_g_fault_isolation_and_cli_entrypoints(self) -> None:
        raw_root = Path(__file__).resolve().parents[1] / "data" / "raw" / "mwi_dataset"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "ds"
            (root / "database").mkdir(parents=True)
            (root / "logs").mkdir()
            (root / "emails").mkdir()
            if raw_root.exists():
                raw_email = raw_root / "emails" / "emails.json"
                raw_log = raw_root / "logs" / "auth_access.log"
                email_sha_before = _sha256(raw_email)
                log_sha_before = _sha256(raw_log)
                shutil.copy2(raw_email, root / "emails" / "emails.json")
                shutil.copy2(raw_log, root / "logs" / "auth_access.log")
                # Corrupt copy of emails.json while leaving raw source untouched
                (root / "emails" / "emails.json").write_text("{corrupt copy", encoding="utf-8")
                self.assertEqual(_sha256(raw_email), email_sha_before)
                self.assertEqual(_sha256(raw_log), log_sha_before)
            else:
                (root / "emails" / "emails.json").write_text("{corrupt copy", encoding="utf-8")
                (root / "logs" / "auth_access.log").write_text(
                    "2026-07-01T00:00:00Z [AUTH] emp_id=EMP-001 status=SUCCESS\n", encoding="utf-8"
                )
            (root / "logs" / "good.csv").write_text("id,val\n1,ok\n", encoding="utf-8")
            (root / "database" / "corrupt.db").write_bytes(b"SQLite format 3\x00" + b"\xff" * 256)
            src_hash_before = _sha256(root / "logs" / "good.csv")

            out1 = Path(tmp) / "out1"
            out2 = Path(tmp) / "out2"
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc1 = profile_cli_main(["--dataset-root", str(root), "--output-dir", str(out1)])
                rc2 = profile_cli_main(["--dataset-root", str(root), "--output-dir", str(out2)])
            self.assertEqual((rc1, rc2), (0, 0))
            self.assertEqual(src_hash_before, _sha256(root / "logs" / "good.csv"))

            j1 = json.loads((out1 / "dataset_profile.json").read_text(encoding="utf-8"))
            j2 = json.loads((out2 / "dataset_profile.json").read_text(encoding="utf-8"))
            self.assertEqual(
                {k: v for k, v in j1.items() if k != "generated_at_utc"},
                {k: v for k, v in j2.items() if k != "generated_at_utc"},
            )
            self.assertIn("Unreadable:", (out1 / "dataset_profile_summary.md").read_text(encoding="utf-8"))

            err_buf = io.StringIO()
            with redirect_stderr(err_buf):
                rc_missing = profile_cli_main(["--dataset-root", str(Path(tmp) / "missing_dir")])
            self.assertEqual(rc_missing, 1)
            self.assertIn("Error:", err_buf.getvalue())

            file_out = Path(tmp) / "existing_file.txt"
            file_out.write_text("blocker", encoding="utf-8")
            err_buf2 = io.StringIO()
            with redirect_stderr(err_buf2):
                rc_bad_out = profile_cli_main(["--dataset-root", str(root), "--output-dir", str(file_out)])
            self.assertEqual(rc_bad_out, 1)

            with self.assertRaises(SystemExit) as sysexit:
                with redirect_stderr(io.StringIO()):
                    profile_cli_main(["--unsupported-arg"])
            self.assertEqual(sysexit.exception.code, 2)

    def test_stage4_live_mwi_dataset_independent_ground_truth_and_immutability(self) -> None:
        raw_root = Path(__file__).resolve().parents[1] / "data" / "raw" / "mwi_dataset"
        if not raw_root.exists():
            self.skipTest("Live MWI dataset directory not present")

        db_path = raw_root / "database" / "mwi_enterprise.db"
        db_sha_before = _sha256(db_path)

        profile = profile_dataset(raw_root)
        summary = profile["summary"]

        disk_files = sorted([p for p in raw_root.rglob("*") if p.is_file()], key=lambda p: p.as_posix())
        disk_bytes = sum(p.stat().st_size for p in disk_files)
        self.assertEqual(summary["total_files"], len(disk_files))
        self.assertEqual(summary["total_bytes"], disk_bytes)
        self.assertEqual(
            summary["counts_by_format"],
            {
                "csv": 2,
                "docx": 5,
                "json_array": 4,
                "jsonl": 1,
                "markdown": 4,
                "pdf": 20,
                "plain_text": 4,
                "sqlite": 1,
                "text_log": 3,
            },
        )
        self.assertEqual(
            profile["warnings"],
            ["slack/messages.json: Timestamp field 'thread_ts' is missing/null in 8 of 650 record(s)."],
        )

        # Independent SQLite ground truth
        conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            cur = conn.cursor()
            tables = [
                r[0]
                for r in cur.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
                ).fetchall()
            ]
            db_prof = profile["sqlite_databases"][0]
            self.assertTrue(db_prof["integrity_check_ok"])
            self.assertEqual(db_prof["foreign_key_check_violations"], 0)
            self.assertEqual(db_prof["table_count"], len(tables))

            prof_by_tbl = {t["name"]: t for t in db_prof["tables"]}
            for tname in tables:
                pt = prof_by_tbl[tname]
                exp_rows = cur.execute(f'SELECT COUNT(*) FROM "{tname}"').fetchone()[0]
                self.assertEqual(pt["row_count"], exp_rows)
                pragma_cols = cur.execute(f'PRAGMA table_info("{tname}")').fetchall()
                exp_pks = [c[1] for c in sorted((x for x in pragma_cols if x[5] > 0), key=lambda y: y[5])]
                self.assertEqual(pt["primary_key"], exp_pks)
                for col in pt["columns"]:
                    exp_nulls = cur.execute(
                        f'SELECT COUNT(*) FROM "{tname}" WHERE "{col["name"]}" IS NULL'
                    ).fetchone()[0]
                    self.assertEqual(col["null_count"], exp_nulls)
                if tname == "channel_status":
                    self.assertNotIn("updated_by", [d["column"] for d in pt["datetime_candidates"]])

            rel_cats = {}
            for rel in db_prof["relationships"]:
                rel_cats[rel["category"]] = rel_cats.get(rel["category"], 0) + 1
            self.assertEqual(rel_cats, {"declared": 12, "empirical": 5})
        finally:
            conn.close()

        self.assertEqual(_sha256(db_path), db_sha_before)


if __name__ == "__main__":
    unittest.main()
