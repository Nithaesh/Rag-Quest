"""Evidence-scoped contradiction candidate tests covering isolation, currencies, units, and non-adjudication (Division 5)."""

from __future__ import annotations

import unittest

from core.evidence.contradictions import detect_contradiction_candidates
from core.evidence.store import EvidenceStore, make_derived_evidence, make_source_evidence


class TestContradictionCandidates(unittest.TestCase):
    """Cover every C8 contradiction requirement cleanly inside isolated evidence pools."""

    def test_conflicting_values_repeats_currencies_units_timestamps_and_isolation(self) -> None:
        pool_a = EvidenceStore(investigation_id="inv-a")
        pool_unrelated = EvidenceStore(investigation_id="inv-unrelated")

        # 1. Same entity/record subject and field with conflicting values
        e1 = make_source_evidence(
            source_type="sql",
            original_source_id="transactions:TXN-100",
            original_locator="[SQL: transactions:TXN-100]",
            content="TXN-100 status=SUCCESS amount=500 INR",
            entity_ids=["CR-101"],
            structured_fields={"txn_id": "TXN-100", "status": "SUCCESS", "amount_inr": 500},
            timestamp_raw="2026-10-10T10:00:00Z",
        )
        e2 = make_source_evidence(
            source_type="log",
            original_source_id="payment_gateway.csv:5",
            original_locator="[LOG: payment_gateway.csv:5]",
            content="TXN-100 status=FAILED amount=500 INR",
            entity_ids=["CR-101"],
            structured_fields={"txn_id": "TXN-100", "status": "FAILED", "amount_inr": 500},
            timestamp_raw="2026-10-10T10:02:00Z",
        )
        pool_a.add(e1)
        pool_a.add(e2)

        # 2. Same value repeated (amount_inr=500) -> agreement, NOT contradiction!
        # 5 & 6. Different currencies / incompatible units -> UNASSESSED, NOT false contradictions!
        e_inr = make_source_evidence(
            source_type="sql",
            original_source_id="payouts:PAY-10",
            original_locator="[SQL: payouts:PAY-10]",
            content="PAY-10 payout 1000 INR, latency 2 sec",
            structured_fields={"payout_id": "PAY-10", "payout_amt": 1000, "currency": "INR", "latency": 2, "unit": "seconds"},
            timestamp_raw="2026-10-11T10:00:00Z",
        )
        e_usd = make_source_evidence(
            source_type="log",
            original_source_id="payment_gateway.csv:9",
            original_locator="[LOG: payment_gateway.csv:9]",
            content="PAY-10 payout 12 USD, latency 2000 ms",
            structured_fields={"payout_id": "PAY-10", "payout_amt": 12, "currency": "USD", "latency": 2000, "unit": "milliseconds"},
            timestamp_raw="2026-10-11T10:00:00Z",
        )
        pool_a.add(e_inr)
        pool_a.add(e_usd)

        # 3 & 4. Different entities & different fields must never collide
        e_other_ent = make_source_evidence(
            source_type="sql",
            original_source_id="employees:EMP-200",
            original_locator="[SQL: employees:EMP-200]",
            content="EMP-200 role=Analyst",
            entity_ids=["EMP-200"],
            structured_fields={"emp_id": "EMP-200", "role": "Analyst", "department": "Finance"},
        )
        e_emp_300 = make_source_evidence(
            source_type="sql",
            original_source_id="employees:EMP-300",
            original_locator="[SQL: employees:EMP-300]",
            content="EMP-300 role=Manager",
            entity_ids=["EMP-300"],
            structured_fields={"emp_id": "EMP-300", "role": "Manager"},
        )
        pool_a.add(e_other_ent)
        pool_a.add(e_emp_300)

        # 10. Unrelated investigation pool contains conflicting role for EMP-200, must NOT leak into pool_a scan
        e_leak = make_source_evidence(
            source_type="email",
            original_source_id="EM-999",
            original_locator="[EMAIL: EM-999]",
            content="EMP-200 role=Director",
            entity_ids=["EMP-200"],
            structured_fields={"emp_id": "EMP-200", "role": "Director"},
        )
        pool_unrelated.add(e_leak)

        # Derived aggregate must not produce bogus row contradiction against source rows
        pool_a.add(
            make_derived_evidence(
                is_aggregate=True,
                exact_sql="SELECT COUNT(*) FROM transactions",
                bound_parameters=[],
                result_data=[{"cnt": 2500}],
                provenance_dict={"is_aggregate": True},
            )
        )

        # Scan with explicit pool + duplicate evidence_ids + missing evidence ID
        scan = detect_contradiction_candidates(
            pool_a,
            evidence_ids=[e1.evidence_id, e2.evidence_id, e1.evidence_id, e_inr.evidence_id, e_usd.evidence_id, e_other_ent.evidence_id, e_emp_300.evidence_id, "EV-MISSING-001"],
        )
        self.assertEqual(scan.missing_evidence_ids, ["EV-MISSING-001"])

        # Conflicting status + conflicting timestamps on TXN-100 caught; amount_inr=500 counted as agreement
        c_fields = {(c.subject_key, c.field_name, c.conflict_kind) for c in scan.contradiction_candidates}
        self.assertIn(("txn_id:TXN-100", "status", "conflicting_attribute_values"), c_fields)
        self.assertIn(("txn_id:TXN-100", "timestamp_utc", "conflicting_timestamps"), c_fields)
        self.assertGreaterEqual(scan.agreements_observed, 1)

        # Different entities / fields / unrelated investigation never flagged
        self.assertFalse(any("EMP-200" in c.subject_key or "EMP-300" in c.subject_key for c in scan.contradiction_candidates))

        # Different currency -> unassessed_comparisons, NOT contradiction candidate
        unassessed_codes = {(u.field_name, u.reason_code) for u in scan.unassessed_comparisons}
        self.assertIn(("payout_amt", "incompatible_currency"), unassessed_codes)
        self.assertFalse(any(c.field_name == "payout_amt" for c in scan.contradiction_candidates))

        # 12 & 13. Non-adjudicated and non-causal/non-fraud guarantee
        for cand in scan.contradiction_candidates:
            self.assertEqual(cand.status, "candidate_contradiction")
            self.assertFalse(cand.adjudicated)
            self.assertNotIn("fraud", cand.reason.lower())
        self.assertIn("no fraud", scan.adjudication_note.lower())

        # 11. Stable deterministic output on repeated call
        scan2 = detect_contradiction_candidates(pool_a)
        self.assertEqual(
            [(c.subject_key, c.field_name, c.value_a, c.value_b) for c in scan.contradiction_candidates],
            [(c.subject_key, c.field_name, c.value_a, c.value_b) for c in scan2.contradiction_candidates],
        )

    def test_unit_conflict_and_transient_log_isolation(self) -> None:
        # Check incompatible unit explicitly without same-name currency noise
        s1 = make_source_evidence(
            source_type="log",
            original_source_id="rtmp_ingest.log:10",
            original_locator="[LOG: rtmp_ingest.log:10]",
            content="duration 120 seconds",
            structured_fields={"subject_key": "EVT-9", "duration": 120, "unit": "seconds"},
            timestamp_raw="2026-10-12T08:00:00Z",
        )
        s2 = make_source_evidence(
            source_type="log",
            original_source_id="rtmp_ingest.log:11",
            original_locator="[LOG: rtmp_ingest.log:11]",
            content="duration 120000 milliseconds",
            structured_fields={"subject_key": "EVT-9", "duration": 120000, "unit": "milliseconds"},
            timestamp_raw="2026-10-12T08:00:00Z",
        )
        # Transient sequential auth logs for EMP-1 at DIFFERENT times are NOT a contradiction
        l1 = make_source_evidence(
            source_type="log",
            original_source_id="auth_access.log:1",
            original_locator="[LOG: auth_access.log:1]",
            content="auth ok",
            entity_ids=["EMP-1"],
            structured_fields={"status": "SUCCESS"},
            timestamp_raw="2026-10-01T08:00:00Z",
        )
        l2 = make_source_evidence(
            source_type="log",
            original_source_id="auth_access.log:2",
            original_locator="[LOG: auth_access.log:2]",
            content="auth fail",
            entity_ids=["EMP-1"],
            structured_fields={"status": "FAILED"},
            timestamp_raw="2026-10-05T08:00:00Z",
        )
        res = detect_contradiction_candidates([s1, s2, l1, l2])
        self.assertEqual(res.contradiction_candidates, [])
        self.assertEqual(len(res.unassessed_comparisons), 1)
        self.assertEqual(res.unassessed_comparisons[0].reason_code, "incompatible_unit")

    def test_exhaustive_div5_store_over_500_records_not_truncated(self) -> None:
        # Reproduces pre-fix truncation where EvidenceStore scans stopped at limit=500.
        store = EvidenceStore(investigation_id="inv-over-500")
        for i in range(520):
            store.add(
                make_source_evidence(
                    source_type="sql",
                    original_source_id=f"batch:R-{i:04d}",
                    original_locator=f"[SQL: batch:R-{i:04d}]",
                    content=f"record {i}",
                    entity_ids=["CR-900"],
                    structured_fields={
                        "subject_key": "PAYOUT_BATCH_900",
                        "status": "FAILED" if i == 515 else "PAID",
                        "amount_inr": "1000.00",
                    },
                    timestamp_raw="2026-10-12T10:00:00Z",
                )
            )
        scan = detect_contradiction_candidates(store)
        self.assertEqual(len(scan.scanned_evidence_ids), 520)
        self.assertGreater(len(scan.contradiction_candidates), 0)
        self.assertTrue(
            any(c.field_name == "status" and c.evidence_b_locator == "[SQL: batch:R-0515]" for c in scan.contradiction_candidates)
        )

    def test_exhaustive_div5_live_mwi_heterogeneous_contradiction_scan(self) -> None:
        # Live MWI TXN-00013 has status=FAILED_REVERSAL in transactions vs status=SUCCESS in payment_gateway.csv
        from pathlib import Path
        import tempfile
        from core.structured.duckdb_store import DuckDBStore, is_duckdb_available
        from core.structured.tools import run_validated_sql, search_logs

        if not is_duckdb_available():
            self.skipTest("duckdb package unavailable")
        root = Path(__file__).resolve().parents[1] / "data" / "raw" / "mwi_dataset"
        real_db = root / "database" / "mwi_enterprise.db"
        if not real_db.exists():
            self.skipTest("Official MWI dataset not present")

        with tempfile.TemporaryDirectory() as tmpdir:
            duck = DuckDBStore(Path(tmpdir) / "live_c8.duckdb")
            duck.import_sqlite_database(real_db, project_root=Path(__file__).resolve().parents[1])
            sql_res = run_validated_sql(
                duck,
                "SELECT txn_id, creator_id, amount_inr, status, created_at FROM transactions WHERE txn_id = ?",
                params=["TXN-00013"],
            )
            self.assertTrue(sql_res["success"])
            self.assertEqual(len(sql_res["data"]["rows"]), 1)

            log_res = search_logs(
                root / "logs",
                query_text="TXN-00013",
                log_files=["payment_gateway.csv"],
            )
            self.assertTrue(log_res["success"])
            self.assertGreater(len(log_res["data"]["records"]), 0)

            pool = EvidenceStore(investigation_id="inv-live-txn-00013")
            pool.add_from_tool_response(sql_res)
            pool.add_from_tool_response(log_res)

            scan = detect_contradiction_candidates(pool)
            self.assertGreaterEqual(len(scan.contradiction_candidates), 1)
            status_cands = [
                c
                for c in scan.contradiction_candidates
                if c.subject_key == "txn_id:TXN-00013" and c.field_name == "status"
            ]
            self.assertGreaterEqual(len(status_cands), 1)
            self.assertEqual(status_cands[0].status, "candidate_contradiction")
            self.assertFalse(status_cands[0].adjudicated)
            vals = {status_cands[0].value_a, status_cands[0].value_b}
            self.assertEqual(vals, {"FAILED_REVERSAL", "SUCCESS"})
