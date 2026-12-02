"""Tests for Division 2 structured log ingestion across real MWI logs and synthetic edge cases."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from core.structured.logs import iter_log_records, load_log_file, load_logs_directory

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATASET_ROOT = PROJECT_ROOT / "data" / "raw" / "mwi_dataset"
LOGS_DIR = DATASET_ROOT / "logs"


class TestLogIngestion(unittest.TestCase):
    """Verify physical line preservation, format handling, and fault tolerance in logs.py."""

    def test_real_dataset_logs_ingestion_and_locators(self) -> None:
        if not LOGS_DIR.is_dir():
            self.skipTest("Official MWI logs directory not present")

        result = load_logs_directory(LOGS_DIR, dataset_root=DATASET_ROOT)
        summaries = result["summaries"]
        records_by_file = result["records_by_file"]

        self.assertEqual(set(summaries.keys()), {
            "auth_access.log",
            "cloud_acl_audit.json",
            "gifting_events.csv",
            "moderation_audit.log",
            "payment_gateway.csv",
            "rtmp_ingest.log",
        })

        # JSONL despite .json extension
        acl_recs = records_by_file["cloud_acl_audit.json"]
        self.assertEqual(len(acl_recs), 8000)
        self.assertEqual(acl_recs[0].record_kind, "jsonl")
        self.assertEqual(acl_recs[0].physical_line_start, 1)
        self.assertEqual(acl_recs[0].physical_line_locator, "[LOG: cloud_acl_audit.json:1]")

        # Mixed k=v and syslog/prose .log files preserve prose without inventing fields
        auth_recs = records_by_file["auth_access.log"]
        self.assertEqual(len(auth_recs), 5000)
        self.assertEqual(summaries["auth_access.log"]["record_kinds"], {"kv_log": 3000, "syslog_prose": 2000})
        prose_auth = next(r for r in auth_recs if r.record_kind == "syslog_prose")
        self.assertEqual(prose_auth.fields, {})
        self.assertIsNotNone(prose_auth.unparsed_message)

        mod_recs = records_by_file["moderation_audit.log"]
        self.assertEqual(len(mod_recs), 5000)
        self.assertEqual(summaries["moderation_audit.log"]["record_kinds"]["kv_log"], 3000)
        self.assertEqual(summaries["moderation_audit.log"]["record_kinds"]["tagged_prose"], 2000)

        rtmp_recs = records_by_file["rtmp_ingest.log"]
        self.assertEqual(len(rtmp_recs), 10000)
        self.assertEqual(summaries["rtmp_ingest.log"]["record_kinds"]["kv_log"], 6000)
        self.assertEqual(summaries["rtmp_ingest.log"]["record_kinds"]["syslog_prose"], 4000)
        # Verify quoted k=v value like msg="Connection reset by peer (OOM)" parsed intact
        err_rec = next(r for r in rtmp_recs if r.tag == "ERROR" and r.fields.get("msg"))
        self.assertIn(" ", err_rec.fields["msg"])

        # CSV files preserve header offset: first data record is physical line 2, data_row_index=0
        for csv_name in ("gifting_events.csv", "payment_gateway.csv"):
            csv_recs = records_by_file[csv_name]
            self.assertEqual(len(csv_recs), 10000)
            self.assertEqual(csv_recs[0].data_row_index, 0)
            self.assertEqual(csv_recs[0].physical_line_start, 2)
            self.assertEqual(csv_recs[0].physical_line_locator, f"[LOG: {csv_name}:2]")
            self.assertEqual(csv_recs[-1].physical_line_start, 10001)

    def test_synthetic_multiline_csv_and_malformed_lines(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            csv_path = root / "multiline.csv"
            csv_path.write_text(
                'timestamp_utc,note\n'
                '2026-07-01T00:00:00Z,"line one\nline two\nline three"\n'
                '2026-07-01T00:01:00Z,single\n'
                'bad-ts,extra,col\n',
                encoding="utf-8",
            )
            csv_recs, _ = load_log_file(csv_path, dataset_root=root)
            self.assertEqual(len(csv_recs), 3)
            self.assertEqual(csv_recs[0].physical_line_start, 2)
            self.assertEqual(csv_recs[0].physical_line_end, 4)
            self.assertEqual(csv_recs[0].data_row_index, 0)
            self.assertEqual(csv_recs[1].physical_line_start, 5)
            self.assertEqual(csv_recs[1].physical_line_end, 5)
            self.assertEqual(csv_recs[2].parse_status, "malformed")
            self.assertEqual(csv_recs[2].physical_line_start, 6)

            jsonl_path = root / "mixed.json"
            jsonl_path.write_text(
                '{"timestamp_utc": "2026-07-01T05:30:00+05:30", "action": "OK"}\n'
                '{broken json line\n'
                '{"action": "NO_TS"}\n',
                encoding="utf-8",
            )
            j_recs = list(iter_log_records(jsonl_path, dataset_root=root))
            self.assertEqual(len(j_recs), 3)
            self.assertEqual(j_recs[0].timestamp_utc, "2026-07-01T00:00:00Z")
            self.assertEqual(j_recs[0].timestamp_status, "normalized_to_utc")
            self.assertEqual(j_recs[1].parse_status, "malformed")
            self.assertEqual(j_recs[1].raw_text, "{broken json line")
            self.assertEqual(j_recs[2].timestamp_status, "missing")

            txt_path = root / "edge.log"
            txt_path.write_text(
                "2026-07-01T00:00:00 [INFO] naive timestamp prose\n"
                "arbitrary unprefixed line kept intact\n",
                encoding="utf-8",
            )
            t_recs, _ = load_log_file(txt_path, dataset_root=root)
            self.assertEqual(len(t_recs), 2)
            self.assertEqual(t_recs[0].timestamp_status, "ambiguous_no_tz")
            self.assertIsNone(t_recs[0].timestamp_utc)
            self.assertEqual(t_recs[0].fields, {})
            self.assertEqual(t_recs[1].record_kind, "unparsed")
            self.assertEqual(t_recs[1].raw_text, "arbitrary unprefixed line kept intact")

    def test_pretty_json_object_and_log_encoding_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pretty = root / "single_obj.json"
            pretty.write_text('{\n  "timestamp_utc": "2026-07-01T00:00:00Z",\n  "event": "INIT"\n}\n', encoding="utf-8")
            p_recs, _ = load_log_file(pretty, dataset_root=root)
            self.assertEqual(len(p_recs), 1)
            self.assertEqual(p_recs[0].record_kind, "json_object")
            self.assertEqual(p_recs[0].event_id, "LOG:single_obj.json:1")

            bad_enc = root / "mixed_bytes.log"
            bad_enc.write_bytes(
                b"2026-07-01T00:00:00Z [AUTH] emp_id=EMP-1 status=OK\n"
                b"2026-07-01T00:01:00Z bad\xffbyte\n"
                b"2026-07-01T00:02:00Z [AUTH] emp_id=EMP-2 status=OK\n"
            )
            b_recs, _ = load_log_file(bad_enc, dataset_root=root)
            self.assertEqual(len(b_recs), 3)
            self.assertEqual(b_recs[0].parse_status, "parsed")
            self.assertEqual(b_recs[1].parse_status, "encoding_error")
            self.assertEqual(b_recs[2].parse_status, "parsed")


if __name__ == "__main__":
    unittest.main()
