"""Unit tests for data-first investigation, pivoting, NL2SQL fallback, and DirectAnswer."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path
from typing import Any

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from core.agents.investigation.helpers import (
    compute_hypothesis_confidence,
    format_inr,
    validate_hypothesis_against_context,
)
from core.agents.investigation.nodes import InvestigationNodeSuite
from core.agents.preflight import check_readiness
from core.agents.tool_models import assert_citation_format
from core.agents.tool_registry import create_default_registry
from core.structured.duckdb_store import DuckDBStore
from core.structured.nl2sql import _deterministic_sql_generator
from core.structured.schema import build_schema_cards_from_duckdb


class _FakeLLM(BaseChatModel):
    outputs: list[str]
    calls: int = 0

    @property
    def _llm_type(self) -> str:
        return "fake-llm"

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        idx = min(self.calls, len(self.outputs) - 1)
        self.calls += 1
        msg = AIMessage(content=self.outputs[idx])
        return ChatResult(generations=[ChatGeneration(message=msg)])


def test_assert_citation_format_accepts_five_formats_and_rejects_bad() -> None:
    assert assert_citation_format("[DOC: MWI_Policy.pdf#p2]") is True
    assert assert_citation_format("[SQL: payouts:PAY-8801]") is True
    assert assert_citation_format("[LOG: cloud_acl_audit.json:14]") is True
    assert assert_citation_format("[EMAIL: EM-0013]") is True
    assert assert_citation_format("[SLACK: SL-0158]") is True

    assert assert_citation_format("file#page=2") is False
    assert assert_citation_format("[DOC: file#]") is False
    assert assert_citation_format("[DOC: ]") is False
    assert assert_citation_format("slack:#finance@2026-11-10") is False
    assert assert_citation_format("sql:SELECT * FROM payouts") is False


def test_hypothesis_validator_rejects_ungrounded_names_ids_and_amounts() -> None:
    ctx = (
        "Table creators(creator_id, handle, kyc_status), payouts(payout_id, net_inr). "
        "INR currency."
    )
    assert validate_hypothesis_against_context(
        "Sarah Jenkins received $140,000 via PAY-9999.", ctx
    )
    assert (
        validate_hypothesis_against_context(
            "A creator with unverified kyc_status received a payout in payouts.", ctx
        )
        == []
    )


def test_deterministic_nl2sql_handles_failing_unverified_and_who_approved(tmp_path: Path) -> None:
    sqlite_path = tmp_path / "mini.sqlite"
    with sqlite3.connect(sqlite_path) as conn:
        conn.execute(
            "CREATE TABLE creators "
            "(creator_id TEXT PRIMARY KEY, handle TEXT, tier TEXT, kyc_status TEXT)"
        )
        conn.execute("CREATE TABLE employees (emp_id TEXT PRIMARY KEY, name TEXT, role TEXT)")
        conn.execute(
            "CREATE TABLE payouts (payout_id TEXT PRIMARY KEY, creator_id TEXT, "
            "net_inr REAL, status TEXT, approved_by TEXT, paid_at TEXT)"
        )
        conn.commit()

    duck = DuckDBStore(tmp_path / "mini.duckdb")
    duck.import_sqlite_database(sqlite_path)
    cards = build_schema_cards_from_duckdb(duck)

    sql, params = _deterministic_sql_generator(
        "Which creator received a Q3 payout despite failing mandatory onboarding requirements "
        "and who approved it?",
        cards,
    )
    assert "JOIN creators AS c" in sql
    assert "LEFT JOIN employees AS e" in sql
    assert "c.kyc_status <> ?" in sql
    assert "VERIFIED" in params


def test_pivot_on_entities_schedules_once_and_never_repeats() -> None:
    reg = create_default_registry(mode="mock", load_env=False)
    nodes = InvestigationNodeSuite(reg)
    state: dict[str, Any] = {
        "config": {"max_tool_calls": 20, "max_evidence_items": 50},
        "evidence_by_id": {
            "e1": {
                "evidence_id": "e1",
                "source_type": "sql",
                "citation": "[SQL: payouts:PAY-8801]",
                "content": "Payout PAY-8801 for CR-208 approved by EMP-040.",
            }
        },
        "tool_results": [],
        "previous_actions": [],
        "pivoted_ids": [],
        "tool_call_count": 0,
        "iteration_count": 1,
        "errors": [],
    }
    first = asyncio.run(nodes.pivot_on_entities(state))
    assert "PAY-8801" in first["pivoted_ids"]
    assert first["tool_call_count"] > 0

    second_state = {**state, **first}
    second = asyncio.run(nodes.pivot_on_entities(second_state))
    assert second["pivoted_ids"] == first["pivoted_ids"]


def test_direct_answer_drops_uncited_items() -> None:
    reg = create_default_registry(mode="mock", load_env=False)
    llm = _FakeLLM(
        outputs=[
            json.dumps(
                {
                    "items": [
                        {
                            "label": "Valid fact",
                            "value": "Payout V-104",
                            "citations": ["[SQL: invoices:V-104]"],
                            "evidence_ids": ["e1"],
                        },
                        {
                            "label": "Uncited hallucination",
                            "value": "Fake person",
                            "citations": ["[SQL: fake:999]"],
                            "evidence_ids": [],
                        },
                    ],
                    "summary": "Valid fact found.",
                    "confidence": 0.9,
                    "gaps": [],
                }
            )
        ]
    )
    nodes = InvestigationNodeSuite(reg)
    nodes._reasoning_llm = None
    # Inject fake LLM via _fast_llm/_reasoning_llm without triggering scripted-test bypass:
    # test answer_question directly by temporarily overriding _get_reasoning_llm
    nodes._get_reasoning_llm = lambda: llm  # type: ignore[method-assign]

    res = asyncio.run(
        nodes.answer_question(
            {
                "question": "Who got paid?",
                "evidence_by_id": {
                    "e1": {
                        "evidence_id": "e1",
                        "source_type": "sql",
                        "citation": "[SQL: invoices:V-104]",
                        "content": "V-104 paid.",
                    }
                },
            }
        )
    )
    da = res["direct_answer"]
    assert len(da["items"]) == 1
    assert da["items"][0]["label"] == "Valid fact"
    assert any("Uncited hallucination" in g for g in da["gaps"])


def test_format_inr_and_confidence_and_readiness(tmp_path: Path, monkeypatch: Any) -> None:
    assert format_inr(420000) == "₹4,20,000"
    conf = compute_hypothesis_confidence(
        ["e1", "e2"], [], {"e1": {"source_type": "sql"}, "e2": {"source_type": "doc"}}
    )
    assert 0.5 < conf <= 0.98

    monkeypatch.setenv("MWI_STORE_DIR", str(tmp_path / "missing_store"))
    monkeypatch.setenv("MWI_DATASET_DIR", str(tmp_path / "missing_data"))
    monkeypatch.delenv("MWI_DUCKDB_PATH", raising=False)
    report = check_readiness(tool_mode="real", load_env=False)
    assert report.data_ready is False
    assert "duckdb" in report.missing


def test_evidence_book_never_evicts_pinned_sql_under_doc_flood() -> None:
    from core.agents.investigation.evidence_book import EvidenceBook

    book = EvidenceBook(global_cap=80)
    for i in range(200):
        book.add(
            {
                "evidence_id": f"doc-{i}",
                "source_type": "DOC",
                "citation": f"[DOC: policy_{i}.pdf#p{(i % 5) + 1}]",
                "content": f"Policy chunk {i}",
                "score": 0.9 - (i * 0.001),
            }
        )

    book.add(
        {
            "evidence_id": "sql-pay-1",
            "source_type": "SQL",
            "citation": "[SQL: payouts:PAY-8801]",
            "content": "payout_id=PAY-8801 | creator_id=CR-208 | net_amount=420000",
            "score": 0.5,
        },
        pinned=True,
    )

    assert "sql-pay-1" in book.items
    assert "sql-pay-1" in book.pinned_ids
    assert len(book.items) <= 80
    assert any(d.get("source_type") == "DOC" for d in book.dropped)
    assert not any(d.get("source_type") == "SQL" for d in book.dropped)


def test_explore_data_deterministic_sql_seed_without_llm() -> None:
    from core.agents.tool_models import Evidence, ToolResult

    recorded_calls: list[dict[str, Any]] = []

    class _FakeTool:
        def is_available(self, mode: str) -> bool:
            return True

    class _SeedRegistry:
        mode = "real"

        def has_tool(self, tool_name: str) -> bool:
            return tool_name in {"get_source_catalog", "query_sql", "search_evidence"}

        def get(self, tool_name: str) -> _FakeTool:
            return _FakeTool()

        async def aexecute(
            self, tool_name: str, payload: dict[str, Any], **kwargs: Any
        ) -> ToolResult:
            recorded_calls.append({"tool_name": tool_name, "payload": payload})
            if tool_name == "get_source_catalog":
                return ToolResult(
                    success=True,
                    tool_name=tool_name,
                    data={
                        "sources": [
                            {"source_id": "creators", "source_type": "SQL"},
                            {"source_id": "payouts", "source_type": "SQL"},
                        ]
                    },
                )
            if tool_name == "query_sql":
                return ToolResult(
                    success=True,
                    tool_name=tool_name,
                    data={
                        "rows": [
                            {
                                "payout_id": "PAY-8801",
                                "creator_id": "CR-208",
                                "kyc_status": "PENDING",
                                "net_amount": 420000,
                                "approved_by": "EMP-040",
                            }
                        ],
                        "sql": payload.get("query", ""),
                        "table_name": "payouts",
                    },
                    evidence=[
                        Evidence(
                            evidence_id="sql-seed-1",
                            source_type="SQL",
                            citation="[SQL: payouts:PAY-8801]",
                            content=(
                                "payout_id=PAY-8801 | creator_id=CR-208 | kyc_status=PENDING "
                                "| net_amount=420000 | approved_by=EMP-040"
                            ),
                            relevance_score=0.95,
                        )
                    ],
                )
            return ToolResult(success=True, tool_name=tool_name, data={"hits": []})

    nodes = InvestigationNodeSuite(_SeedRegistry())  # type: ignore[arg-type]
    nodes._get_fast_llm = lambda: _FakeLLM(outputs=["{}"])  # type: ignore[method-assign]
    state = asyncio.run(
        nodes.explore_data(
            {
                "question": "Which creator received a major payout despite failing onboarding?",
                "config": {"max_evidence_items": 80},
            }
        )
    )
    sql_calls = [c for c in recorded_calls if c["tool_name"] == "query_sql"]
    assert sql_calls, "Expected deterministic query_sql seed call"
    assert all(c["payload"].get("use_llm") is False for c in sql_calls)
    assert state["pinned_evidence_ids"], "Expected SQL seed rows to be pinned"
    pinned_id = state["pinned_evidence_ids"][0]
    assert "PAY-8801" in state["evidence_by_id"][pinned_id]["content"]
    assert "420000" in state["evidence_by_id"][pinned_id]["content"]


def test_answer_question_extractive_fallback_when_llms_fail() -> None:
    from core.llm.exceptions import LLMProviderExhaustedError

    class _FailingLLM:
        def with_structured_output(self, schema: Any) -> Any:
            raise LLMProviderExhaustedError("All providers unavailable")

        async def ainvoke(self, prompt: Any) -> Any:
            raise LLMProviderExhaustedError("All providers unavailable")

    nodes = InvestigationNodeSuite(create_default_registry("mock"))
    nodes._get_reasoning_llm = lambda: _FailingLLM()  # type: ignore[method-assign,return-value]
    nodes._get_fast_llm = lambda: _FailingLLM()  # type: ignore[method-assign,return-value]
    res = asyncio.run(
        nodes.answer_question(
            {
                "question": "Which creator received a major Q3 payout despite failing onboarding?",
                "pinned_evidence_ids": ["ev-sql-1"],
                "evidence_by_id": {
                    "ev-sql-1": {
                        "evidence_id": "ev-sql-1",
                        "source_type": "SQL",
                        "citation": "[SQL: payouts:PAY-8801]",
                        "content": (
                            "payout_id=PAY-8801 | creator_id=CR-208 | name=AetherStream | "
                            "kyc_status=PENDING | net_amount=420000 | approved_by=EMP-040"
                        ),
                        "score": 0.99,
                    },
                    "ev-doc-1": {
                        "evidence_id": "ev-doc-1",
                        "source_type": "DOC",
                        "citation": "[DOC: policy.pdf#p1]",
                        "content": "Creators must complete KYC before payout.",
                        "score": 0.85,
                    },
                },
            }
        )
    )
    da = res["direct_answer"]
    assert da is not None
    blob = f"{da}"
    assert "CR-208" in blob
    assert "PAY-8801" in blob
    assert "420000" in blob or "₹4,20,000" in blob
    assert "EMP-040" in blob
    assert "[SQL: payouts:PAY-8801]" in blob


def test_debug_endpoint_returns_trace() -> None:
    from fastapi.testclient import TestClient

    from apps.api.main import app

    with TestClient(app) as client:
        store = app.state.investigations
        store["run-debug-test"] = {
            "status": "completed",
            "question": "Test question",
            "report": {
                "tool_mode": "real",
                "data_ready": True,
                "degraded_local_model": False,
                "llm_usage": {"total_calls": 2},
            },
            "debug_trace": {
                "nodes": [{"node": "explore_data", "tool_calls": 1}],
                "dropped_evidence": {"DOC": 3},
            },
        }
        try:
            resp = client.get("/api/investigate/run-debug-test/debug")
            assert resp.status_code == 200
            body = resp.json()
            assert body["run_id"] == "run-debug-test"
            assert body["debug_trace"]["dropped_evidence"] == {"DOC": 3}
            assert body["tool_mode"] == "real"
        finally:
            store.pop("run-debug-test", None)


def test_normalize_citations_rewrites_ids_and_strips_unknown() -> None:
    from core.agents.investigation.citations import normalize_citations

    evidence = {
        "query_sql-1-27b80a21e7": {
            "evidence_id": "query_sql-1-27b80a21e7",
            "citation": "[SQL: payouts:PAY-8801]",
        },
        "78d7a36e4ea7c03c466914ba": {
            "evidence_id": "78d7a36e4ea7c03c466914ba",
            "citation": "[DOC: policy.pdf#p1]",
        },
    }
    text = (
        "Paid [query_sql-1-27b80a21e7] under [78d7a36e4ea7c03c466914ba] "
        "and [query_sql-1-27b80a21e7] despite [unknown-bracket]."
    )
    normalized, gaps = normalize_citations(text, evidence)
    assert "[SQL: payouts:PAY-8801]" in normalized
    assert "[DOC: policy.pdf#p1]" in normalized
    assert "query_sql-1-27b80a21e7" not in normalized
    assert "78d7a36e4ea7c03c466914ba" not in normalized
    assert "unknown-bracket" not in normalized
    assert normalized.count("[SQL: payouts:PAY-8801]") == 1
    assert any("unknown-bracket" in g for g in gaps)


def test_citation_validator_accepts_logged_docs_and_rejects_empty() -> None:
    from core.agents.tool_models import repair_citation

    logged_valid = [
        "[DOC: sre_oncall_runbook.md#9. On-Call Handoff & Postmortem SLA Checklist]",
        "[DOC: changelog_transcoder_v4.txt#Last Updated   : 2026-11-25T07:30:00Z (EM-0165)]",
        "[DOC: hdfc_fraud_alert_nov17.txt#"
        "HDFC CORPORATE BANK — AUTOMATED AML & VELOCITY FRAUD ALERT]",
    ]
    for cit in logged_valid:
        assert assert_citation_format(cit), f"Expected valid citation: {cit}"

    dirty = "[DOC: sre_oncall_runbook.md#`9. On-Call`\nHandoff & Postmortem SLA Checklist]"
    repaired = repair_citation(dirty)
    assert repaired == "[DOC: sre_oncall_runbook.md#9. On-Call Handoff & Postmortem SLA Checklist]"
    assert assert_citation_format(repaired)

    for empty_cit in ("[DOC: ]", "[EMAIL: ]", "[SQL: payouts:]", "[SLACK:   ]"):
        assert repair_citation(empty_cit) is None


def test_sql_evidence_from_joined_row_emits_per_table_citations() -> None:
    from types import SimpleNamespace

    from core.agents.developer_b_adapters import _sql_evidence_from_response

    cards = [
        SimpleNamespace(
            table_name="payouts",
            primary_key=["payout_id"],
            foreign_keys=[
                {"from_column": "creator_id", "to_table": "creators"},
                {"from_column": "approved_by", "to_table": "employees"},
            ],
        ),
        SimpleNamespace(table_name="creators", primary_key=["creator_id"], foreign_keys=[]),
        SimpleNamespace(table_name="employees", primary_key=["emp_id"], foreign_keys=[]),
    ]
    resp = {
        "data": {
            "rows": [
                {
                    "payout_id": "PAY-8801",
                    "creator_id": "CR-208",
                    "approved_by": "EMP-040",
                    "net_inr": 420000,
                }
            ],
            "sql": "SELECT * FROM payouts JOIN creators JOIN employees",
        },
        "source_references": ["[SQL: payouts:PAY-8801]"],
    }
    ev_list = _sql_evidence_from_response(resp, tool_name="query_sql", schema_cards=cards)
    cits = {ev.citation for ev in ev_list}
    assert "[SQL: payouts:PAY-8801]" in cits
    assert "[SQL: creators:CR-208]" in cits
    assert "[SQL: employees:EMP-040]" in cits
    assert len(cits) == 3


def test_verify_verbatim_quote_rejects_paraphrase() -> None:
    from core.agents.investigation.nodes import _verify_verbatim_quote

    ev_map = {
        "doc-1": {
            "evidence_id": "doc-1",
            "source_type": "DOC",
            "content": "Creators must complete full KYC verification before any payout.",
        }
    }
    ok_exact, gap_exact = _verify_verbatim_quote(
        'Rule: "complete full KYC verification before any payout" '
        "versus Record: kyc_status=PENDING",
        ["doc-1"],
        ev_map,
    )
    assert ok_exact is True
    assert gap_exact is None

    ok_para, gap_para = _verify_verbatim_quote(
        'Rule: "All creators are required to finish onboarding first" '
        "versus Record: kyc_status=PENDING",
        ["doc-1"],
        ev_map,
    )
    assert ok_para is False
    assert gap_para is not None


def test_nl2sql_has_no_literal_dates_and_uses_calendar_config() -> None:
    import re

    from core.structured.nl2sql import _load_calendar_config

    src = Path("core/structured/nl2sql.py").read_text(encoding="utf-8")
    assert not re.search(r"\b20\d{2}-\d{2}-\d{2}\b", src), "nl2sql.py must not hardcode literal dates"
    windows, lags = _load_calendar_config()
    assert windows, "Expected calendar.yaml windows"
    assert lags.get("payouts.paid_at") == 15


def test_email_ingestion_fixture_produces_email_chunks_and_attachment_metadata(
    tmp_path: Path,
) -> None:
    from core.ingest.chunk import chunk_items
    from core.ingest.detect import detect_sources
    from core.ingest.parse_text import parse_email_attachments, parse_emails

    (tmp_path / "emails").mkdir()
    (tmp_path / "attachments").mkdir()
    (tmp_path / "attachments" / "note.txt").write_text("KYC override note.", encoding="utf-8")
    (tmp_path / "emails" / "emails.json").write_text(
        json.dumps(
            [
                {
                    "email_id": "EM-0013",
                    "from": "arjun@mwi.in",
                    "to": ["priya@mwi.in"],
                    "subject": "Exception request for CR-208",
                    "timestamp": "2026-10-04T09:00:00Z",
                    "body": "Please approve PAY-8801 for CR-208 despite PAN mismatch.",
                    "attachments": ["attachments/note.txt"],
                }
            ]
        ),
        encoding="utf-8",
    )
    sources = detect_sources(tmp_path)
    email_src = next(s for s in sources if s.file_type == "email")
    emails = parse_emails(email_src.path, source_id=email_src.source_id)
    assert len(emails) == 1
    chunks = chunk_items(emails)
    assert any(c.source_type == "EMAIL" and c.source_ref == "EM-0013" for c in chunks)
    att_map = parse_email_attachments(
        emails, attachments_dir=tmp_path / "attachments", raw_root=tmp_path
    )
    assert att_map, "Expected attachment metadata linked to parent email"
    assert att_map[0].metadata.get("email_id") == "EM-0013"


def test_normalize_citations_double_brackets_and_stray_brackets() -> None:
    from core.agents.investigation.citations import (
        normalize_citations,
        sanitize_short_explanation,
        strip_system_status_lines,
    )

    ev = {
        "ev-1": {"evidence_id": "ev-1", "citation": "[SQL: payouts:PAY-8801]"},
    }
    text = "Paid [[SQL: payouts:PAY-8801]] and [ [SQL: payouts:PAY-8801] ] via [ev-1] ] ]."
    norm, _ = normalize_citations(text, ev)
    assert "[SQL: payouts:PAY-8801]" in norm
    assert "[[" not in norm
    assert "]]" not in norm
    assert "] ]" not in norm

    clean_exp = sanitize_short_explanation(
        "Wait, let me double check Q3. Approved by EMP-040. Extra detail."
    )
    assert clean_exp == "Approved by EMP-040."

    filtered = strip_system_status_lines(
        "Investigation Budget Status: Exhausted.\nCreator CR-208 received PAY-8801."
    )
    assert "Budget Status" not in filtered
    assert "CR-208" in filtered


def test_per_item_citations_derived_primary_only_and_confidence() -> None:
    from core.agents.investigation.nodes import (
        _compute_derived_sql_items,
        _compute_direct_answer_confidence,
        _filter_citations_for_item,
    )

    ev_map = {
        "e1": {"evidence_id": "e1", "source_type": "SQL", "content": "payout_id=PAY-8801, net_inr=420000"},
        "e2": {"evidence_id": "e2", "source_type": "SLACK", "content": "SL-0197 rush batch approved by Priya"},
    }
    valid = {"[SQL: payouts:PAY-8801]": "e1", "[SLACK: SL-0197]": "e2"}
    kept = _filter_citations_for_item(
        "How much", "Net amount ₹4,20,000 for PAY-8801", ["[SQL: payouts:PAY-8801]", "[SLACK: SL-0197]"], valid, ev_map
    )
    assert kept == ["[SQL: payouts:PAY-8801]"]

    pinned = [
        {
            "evidence_id": "e1",
            "source_type": "SQL",
            "citation": "[SQL: payouts:PAY-8801]",
            "content": "payout_id=PAY-8801, gross_inr=600000, platform_fee_inr=180000, net_inr=420000",
        },
        {
            "evidence_id": "e3",
            "source_type": "SQL",
            "citation": "[SQL: payouts:PAY-9101]",
            "content": "payout_id=PAY-9101, gross_inr=800000, platform_fee_inr=80000, net_inr=720000",
        },
    ]
    derived = _compute_derived_sql_items(pinned, primary_entities={"PAY-8801"})
    assert len(derived) == 1
    assert derived[0].citations == ["[SQL: payouts:PAY-8801]"]
    assert "[SQL:" not in derived[0].label

    conf = _compute_direct_answer_confidence(derived, ev_map, ["gap1"], ["EMAIL"], True)
    assert 0.05 <= conf < 0.90


def test_slack_anchor_only_and_docx_locator() -> None:
    from core.ingest.chunk import chunk_items
    from core.ingest.parse_docx import _build_section_record
    from core.ingest.parse_text import SlackMessage

    msgs = [
        SlackMessage(
            source_id="slk",
            source_path=Path("messages.json"),
            source_ref="SL-0001",
            message_id="SL-0001",
            channel_id="C1",
            channel_name="finance",
            user_id="U1",
            user_name="alice",
            timestamp="2026-10-05T10:00:00Z",
            text="Neighbor message before",
        ),
        SlackMessage(
            source_id="slk",
            source_path=Path("messages.json"),
            source_ref="SL-0002",
            message_id="SL-0002",
            channel_id="C1",
            channel_name="finance",
            user_id="U2",
            user_name="bob",
            timestamp="2026-10-05T10:01:00Z",
            text="Anchor message about PAY-8801",
        ),
    ]
    chunks = chunk_items(msgs)
    sl2 = next(c for c in chunks if c.source_ref == "SL-0002")
    assert "Anchor message about PAY-8801" in sl2.text
    assert "Neighbor message before" not in sl2.text
    assert "Neighbor message before" in sl2.metadata.get("context", "")

    sec = _build_section_record(
        source_id="doc1",
        resolved_path=Path("Checklist.docx"),
        section_index=1,
        total_sections=1,
        heading="",
        heading_level=0,
        heading_path=[],
        raw_blocks=["Intro table"],
        ordered_blocks=["Intro table"],
        tables_markdown=[],
        doc_title=None,
        doc_author=None,
    )
    assert sec.locator == "s1"


def test_pivot_scoping_ignores_generic_doc_noise_and_pivots_cooccurring() -> None:
    from core.agents.investigation.helpers import extract_scoped_pivots

    ev_map = {
        "sql-1": {
            "evidence_id": "sql-1",
            "source_type": "SQL",
            "citation": "[SQL: payouts:PAY-8801]",
            "content": "payout_id=PAY-8801, creator_id=CR-208, approved_by=EMP-040",
        },
        "doc-noise": {
            "evidence_id": "doc-noise",
            "source_type": "DOC",
            "citation": "[DOC: handbook.pdf#p1]",
            "content": "Contacts: CR-999, EMP-999, CR-998, EMP-998, CR-997, EMP-997, CR-996",
        },
        "email-co": {
            "evidence_id": "email-co",
            "source_type": "EMAIL",
            "citation": "[EMAIL: EM-0013]",
            "content": "EMP-031 requested exception for CR-208 payout PAY-8801.",
        },
    }
    pivots = extract_scoped_pivots(ev_map, ["PAY-8801", "CR-208", "EMP-040"])
    pivoted_ids = {eid for _, _, eid, _ in pivots}
    assert {"PAY-8801", "CR-208", "EMP-040", "EMP-031"}.issubset(pivoted_ids)
    assert "CR-999" not in pivoted_ids
    assert "EMP-999" not in pivoted_ids


def test_logs_exclude_db_and_slack_json_and_drop_record_n(tmp_path: Path) -> None:
    from core.structured.logs import is_log_source_file

    db_file = tmp_path / "mwi_enterprise.db"
    db_file.write_bytes(b"sqlite")
    slack_file = tmp_path / "messages.json"
    slack_file.write_text("[]", encoding="utf-8")
    log_file = tmp_path / "auth_access.log"
    log_file.write_text("2026-10-05T10:00:00Z [AUTH] emp_id=EMP-040\n", encoding="utf-8")

    assert is_log_source_file(db_file) is False
    assert is_log_source_file(slack_file) is False
    assert is_log_source_file(log_file) is True


def test_preflight_missing_emails_sets_data_ready_false(tmp_path: Path, monkeypatch: Any) -> None:
    raw = tmp_path / "raw"
    raw.mkdir()
    for i in range(12):
        (raw / f"doc_{i}.pdf").write_bytes(b"%PDF-1.4")
    (raw / "auth_access.log").write_text("line\n", encoding="utf-8")
    monkeypatch.setenv("MWI_DATASET_DIR", str(raw))
    monkeypatch.setenv("MWI_STORE_DIR", str(tmp_path / "store"))
    report = check_readiness(tool_mode="real", load_env=False)
    assert "emails.json" in report.missing_files
    assert report.data_ready is False


def test_report_mapping_omits_empty_sections_and_formats_timeline() -> None:
    from apps.api.routes.investigate import _map_report_for_frontend

    mapped = _map_report_for_frontend(
        {
            "question": "Which creator received a major payout?",
            "objective": "Identify creator",
            "executive_summary": "AetherStream (CR-208) received PAY-8801.",
            "findings": [{"description": "Some finding"}],
            "evidence": [
                {
                    "evidence_id": "sl-1",
                    "source_type": "SLACK",
                    "citation": "[SLACK: SL-0197]",
                    "content": "PAY-8801 went PAID",
                    "timestamp": "2026-10-05T11:30:00Z",
                }
            ],
            "direct_answer": {"items": [{"citations": ["[SQL: payouts:PAY-8801]"]}]},
        }
    )
    assert mapped["ranked_root_causes"] == []
    assert mapped["recommendations"] == []
    assert mapped["timeline"] == [
        {"ts": "2026-10-05 11:30 UTC", "event": "PAY-8801 went PAID [SLACK: SL-0197]"}
    ]


def test_upload_source_file_calls_run_ingestion(tmp_path: Path, monkeypatch: Any) -> None:
    from fastapi.testclient import TestClient

    from apps.api.main import app

    monkeypatch.chdir(tmp_path)
    called: list[Path] = []

    def _fake_run_ingestion(*, raw_dir: Path | None = None, **kwargs: Any) -> Any:
        if raw_dir is not None:
            called.append(raw_dir)
        return None

    monkeypatch.setattr("scripts.ingest_all.run_ingestion", _fake_run_ingestion)

    with TestClient(app) as client:
        resp = client.post(
            "/api/sources/upload",
            files={"file": ("emails.json", b"[]", "application/json")},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["name"] == "emails.json"
        assert body["detectedType"] == "EMAIL"
        assert body["status"] == "ready"
        assert (tmp_path / "data" / "raw" / "emails.json").is_file()
        assert called == [Path("data/raw")]


def test_round8_composer_reasons_policy_actors_timeline_and_coverage() -> None:
    from core.agents.investigation.answer_composer import compose_answer

    evidence_by_id = {
        "sql-acct": {
            "evidence_id": "sql-acct",
            "source_type": "SQL",
            "citation": "[SQL: accounts:AC-901]",
            "content": "account_id=AC-901, handle=NovaMedia, tier=Gold, kyc_status=PENDING, watch_hours=24500",
        },
        "sql-tx": {
            "evidence_id": "sql-tx",
            "source_type": "SQL",
            "citation": "[SQL: payouts:TX-700]",
            "content": "payout_id=TX-700, account_id=AC-901, gross_inr=500000, net_inr=350000, fee_pct=30, approved_by=EMP-902, paid_at=2026-11-02T10:00:00Z",
        },
        "sql-emp-req": {
            "evidence_id": "sql-emp-req",
            "source_type": "SQL",
            "citation": "[SQL: employees:EMP-901]",
            "content": "emp_id=EMP-901, name=Rohan Verma, email=rohan.verma@example.test",
        },
        "sql-emp-app": {
            "evidence_id": "sql-emp-app",
            "source_type": "SQL",
            "citation": "[SQL: employees:EMP-902]",
            "content": "emp_id=EMP-902, name=Meera Iyer, email=meera.iyer@example.test",
        },
        "doc-p1": {
            "evidence_id": "doc-p1",
            "source_type": "DOC",
            "citation": "[DOC: Payout_Policy.pdf#p1]",
            "content": "Gold tier requires kyc_status = 'VERIFIED' and watch_hours >= 10000 before disbursement.",
        },
        "doc-p2": {
            "evidence_id": "doc-p2",
            "source_type": "DOC",
            "citation": "[DOC: Payout_Policy.pdf#p2]",
            "content": "Manual overrides are prohibited when kyc_status = 'PENDING'.",
        },
        "doc-sum": {
            "evidence_id": "doc-sum",
            "source_type": "DOC",
            "citation": "[DOC: Q4_Financial_Summary.pdf#p2]",
            "content": "AC-901 NovaMedia received TX-700 for ₹3,50,000 net.",
        },
        "em-1": {
            "evidence_id": "em-1",
            "source_type": "EMAIL",
            "citation": "[EMAIL: EM-9001]",
            "timestamp": "2026-11-01T09:00:00Z",
            "metadata": {"thread_id": "thr-900"},
            "content": (
                "From: rohan.verma@example.test\nTo: meera.iyer@example.test\n"
                "Subject: Exception for AC-901\nDate: 2026-11-01T09:00:00Z\n\n"
                "NovaMedia is an independent partner-tier creator who logged 24500 watch hours. "
                "We need an urgent exception because their tax form had a name mismatch and kyc_status is PENDING ahead of the festive deadline. "
                "Please release TX-700 today."
            ),
        },
        "sl-1": {
            "evidence_id": "sl-1",
            "source_type": "SLACK",
            "citation": "[SLACK: SL-9001]",
            "timestamp": "2026-11-01T09:15:00Z",
            "metadata": {"thread_id": "thr-900"},
            "content": "[#finance | 2026-11-01T09:15:00Z] Due to the urgent deadline on AC-901, approved TX-700.",
        },
        "sl-unrelated": {
            "evidence_id": "sl-unrelated",
            "source_type": "SLACK",
            "citation": "[SLACK: SL-9999]",
            "timestamp": "2026-11-01T08:00:00Z",
            "content": "[#random | 2026-11-01T08:00:00Z] Meera Iyer is out for lunch.",
        },
    }
    da, policy_checks, timeline, _cov = compose_answer(
        question="Which account received TX-700 despite pending KYC? How much was paid and who approved it?",
        evidence_by_id=evidence_by_id,
        primary_entities=["AC-901", "TX-700", "NovaMedia", "Meera Iyer", "EMP-902"],
    )
    req_item = next(it for it in da.headline if it.label == "Request and reason")
    assert "urgent exception because" in req_item.value
    assert "independent partner-tier" not in req_item.value
    assert "Rohan Verma (EMP-901)" in req_item.value
    assert "[SQL: employees:EMP-901]" in req_item.citations

    viol_items = [it for it in da.headline if it.label == "Policy / control violation"]
    assert viol_items, f"Expected Policy / control violation item in {da.headline}"
    assert "violates rule" in viol_items[0].value
    assert any("Payout_Policy.pdf#p1" in c for c in (s.citations[0] for s in da.supporting if s.citations))
    assert any("Q4_Financial_Summary.pdf#p2" in c for c in (s.citations[0] for s in da.supporting if s.citations))

    tl_cits = {e["citation"] for e in timeline}
    assert "[SQL: payouts:TX-700]" in tl_cits
    assert "[EMAIL: EM-9001]" in tl_cits
    assert "[SLACK: SL-9001]" in tl_cits
    assert "[SLACK: SL-9999]" not in tl_cits
    assert all(not e["event"].startswith("[#") for e in timeline)


def test_round8_stub_filtering_verbatim_nbsp_and_contradictions_format() -> None:
    from apps.api.routes.investigate import _map_report_for_frontend
    from core.agents.investigation.evidence_book import EvidenceBook
    from core.agents.investigation.nodes import _verify_verbatim_quote

    book = EvidenceBook()
    assert book.add({"evidence_id": "stub-1", "citation": "[SQL: creators:CR-1]", "content": "Grounded record from resolve_entity"}) is False

    ok, gap = _verify_verbatim_quote(
        'Policy says "kyc_status must be VERIFIED."',
        ["doc-1"],
        {"doc-1": {"content": "Policy says kyc_status\u00a0must be VERIFIED"}},
    )
    assert ok, f"Expected NBSP/punctuation-normalized verbatim match, got gap={gap}"

    mapped = _map_report_for_frontend(
        {
            "question": "Why did it fail?",
            "objective": "Test",
            "executive_summary": "Done",
            "evidence": [
                {"evidence_id": "s1", "source_type": "SQL", "citation": "[SQL: a:1]", "content": "Grounded record from resolve_entity"},
                {"evidence_id": "e1", "source_type": "SQL", "citation": "[SQL: a:2]", "content": "id=2"},
            ],
            "direct_answer": {
                "headline": [{"label": "Stub", "value": "Grounded record from resolve_entity", "citations": ["[SQL: a:1]"]}],
                "items": [{"label": "Stub", "value": "Grounded record from resolve_entity", "citations": ["[SQL: a:1]"]}],
                "supporting": [],
            },
            "policy_checks": ["Rule check passed: \"x\" [DOC: p.pdf#p1]"],
            "contradictions": ["0 pairs checked"],
            "diagnostics": {"mode": "deterministic composer", "llm_ready": False, "degraded": True},
        }
    )
    blob = f"{mapped}"
    assert "Grounded record from" not in blob
    assert mapped["contradictions"] == ["none"]
    assert mapped["diagnostics"]["mode"] == "deterministic composer"


def test_final_round_no_internal_ids_and_processing_notes_moved_to_diagnostics() -> None:
    import re

    from apps.api.routes.investigate import _map_report_for_frontend

    mapped = _map_report_for_frontend(
        {
            "question": "Who approved the payout?",
            "objective": "Verify payout",
            "executive_summary": "Approved (as shown in query_sql-1-27b80a21e7) and 78d7a36e4ea7c03c466914ba.",
            "grounded_conclusion": "Details in query_sql-1-27b80a21e7.",
            "hypotheses": [
                {
                    "hypothesis_id": "H-1",
                    "statement": "Payout issued per query_sql-1-27b80a21e7",
                    "status": "SUPPORTED",
                    "supporting_evidence_ids": ["query_sql-1-27b80a21e7"],
                }
            ],
            "evidence": [
                {
                    "evidence_id": "query_sql-1-27b80a21e7",
                    "source_type": "SQL",
                    "citation": "[SQL: payouts:PAY-999]",
                    "content": "payout_id=PAY-999",
                },
                {
                    "evidence_id": "78d7a36e4ea7c03c466914ba",
                    "source_type": "DOC",
                    "citation": "[DOC: Policy.pdf#p1]",
                    "content": "Policy text",
                },
            ],
            "direct_answer": {
                "summary": "See query_sql-1-27b80a21e7",
                "headline": [
                    {
                        "label": "Payout",
                        "value": "PAY-999 (as shown in query_sql-1-27b80a21e7)",
                        "citations": ["[SQL: payouts:PAY-999]"],
                        "evidence_ids": ["query_sql-1-27b80a21e7"],
                    }
                ],
                "items": [],
                "supporting": [],
            },
            "timeline": [
                {
                    "ts": "2026-10-05T10:00:00Z",
                    "event": "Event from query_sql-1-27b80a21e7",
                    "citation": "[SQL: payouts:PAY-999]",
                }
            ],
            "evidence_gaps": [
                "Dropped unverified policy quote",
                "No log evidence found for this payout.",
            ],
            "warnings": ["LLM fallback to deterministic composer"],
        }
    )
    internal_re = re.compile(
        r"\b(?:query_sql|resolve_entity|search_comms|search_documents|search_logs)-\d+-[a-f0-9]+\b|\b[a-f0-9]{24}\b"
    )
    user_texts = [
        mapped["summary"],
        mapped["report_markdown"],
        *[h["statement"] for h in mapped["hypotheses"]],
        *[tl["event"] for tl in mapped["timeline"]],
        mapped["direct_answer"]["summary"],
        *[it["value"] for it in mapped["direct_answer"]["headline"]],
    ]
    for txt in user_texts:
        assert not internal_re.search(txt), f"Internal ID leaked into user text: {txt}"
    assert "[SQL: payouts:PAY-999]" in mapped["summary"]
    assert "[DOC: Policy.pdf#p1]" in mapped["summary"]
    assert mapped["gaps"] == ["No log evidence found for this payout."]
    assert len(mapped["diagnostics"].get("notes") or []) >= 2


def test_phase3_full_scan_log_aggregation_and_sla_elapsed_excess(tmp_path: Path) -> None:
    from core.agents.investigation.answer_composer import compose_answer
    from core.structured.tools import search_logs

    log_file = tmp_path / "audit.json"
    rows = [
        {
            "timestamp_utc": f"2026-11-10T09:{i:02d}:00Z",
            "action": "GET_OBJECT",
            "actor_ip": "198.51.100.77",
            "resource": "s3://bucket-test/file.bin",
            "bytes_sent": 1000,
        }
        for i in range(25)
    ]
    import json

    log_file.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    resp = search_logs(tmp_path, query_text="198.51.100.77", limit=5)
    assert resp["success"] is True
    assert resp["data"]["total_matched"] == 25
    assert resp["data"]["aggregates"]["sum_bytes"] == 25000
    assert len(resp["data"]["records"]) == 5

    # Derived elapsed vs excess SLA calculation + template-leak suppression
    da, _pc, _tl, _cov = compose_answer(
        question="What is the notification SLA status for INC-900?",
        evidence_by_id={
            "sql-inc": {
                "evidence_id": "sql-inc",
                "source_type": "SQL",
                "citation": "[SQL: incidents:INC-900]",
                "content": "incident_id=INC-900, severity=SEV-1, detected_at=2026-11-12T14:10:00Z, notified_at=2026-11-12T19:45:00Z",
            },
            "doc-sla": {
                "evidence_id": "doc-sla",
                "source_type": "DOC",
                "citation": "[DOC: Playbook.pdf#p1]",
                "content": "SEV-1 incidents require customer notification within 2 hours of detection.",
            },
        },
        primary_entities=["INC-900"],
    )
    sla_item = next(it for it in da.headline if it.label == "SLA / time limit")
    assert "elapsed 5h35m, limit 2h, exceeded by 3h35m" in sla_item.value
    assert not any(it.label == "Request and reason" for it in da.headline)
    assert "per ;" not in f"{da}" and "()" not in f"{da}"


def test_universal_mode_router_and_wall_clock_budget() -> None:
    import time

    from fastapi.testclient import TestClient

    from apps.api.main import app
    from core.agents.investigation.config import InvestigationConfig
    from core.agents.investigation.routing import evaluate_stopping_decision
    from core.agents.mode_router import classify_query_mode

    mode_ask, _ = classify_query_mode("Explain the transformer attention mechanism from the uploaded PDF.")
    assert mode_ask == "ask"
    mode_sum, _ = classify_query_mode("Summarize the key takeaways in this document.")
    assert mode_sum == "ask"
    mode_inv, _ = classify_query_mode("Investigate why the payout violated policy and show the timeline.")
    assert mode_inv == "investigate"

    with TestClient(app) as client:
        resp = client.post("/api/classify-mode", json={"question": "Explain chapter 2 from the PDF"})
        assert resp.status_code == 200
        assert resp.json()["mode"] == "ask"

    cfg = InvestigationConfig(max_iterations=7, max_wall_seconds=15.0)
    decision, reason, exhausted = evaluate_stopping_decision(
        {
            "config": cfg.model_dump(),
            "started_at": time.monotonic() - 20.0,
            "iteration_count": 2,
            "tool_call_count": 5,
        },
        has_available_tools=True,
    )
    assert decision == "FINISH"
    assert exhausted is True
    assert "wall-clock" in reason


def test_list_sources_returns_empty_when_no_files_and_syncs_new_files(
    tmp_path: Path, monkeypatch: Any
) -> None:
    from fastapi.testclient import TestClient

    from apps.api.dependencies import get_tool_registry
    from apps.api.main import app

    monkeypatch.chdir(tmp_path)
    (tmp_path / "data" / "raw").mkdir(parents=True, exist_ok=True)

    class _StubReg:
        mode = "real"

        async def aexecute(self, name: str, args: dict[str, Any]) -> Any:
            return type("Res", (), {"data": {"sources": [{"source_id": "stale", "size_bytes": 10}]}})()

    app.dependency_overrides[get_tool_registry] = lambda: _StubReg()
    try:
        with TestClient(app) as client:
            resp = client.get("/api/sources")
            assert resp.status_code == 200
            assert resp.json() == []

            (tmp_path / "data" / "raw" / "notes.pdf").write_bytes(b"%PDF-1.4 test")
            called: list[Path] = []
            monkeypatch.setattr(
                "scripts.ingest_all.run_ingestion",
                lambda *, raw_dir=None, **kw: called.append(raw_dir),
            )
            resp2 = client.get("/api/sources")
            assert resp2.status_code == 200
            assert called == [Path("data/raw")]

            # Once manifest.json matches the file in data/raw/, polling should NOT re-ingest
            import json as _json

            (tmp_path / "data" / "store").mkdir(parents=True, exist_ok=True)
            (tmp_path / "data" / "store" / "manifest.json").write_text(
                _json.dumps(
                    {
                        "entries": {
                            "notes.pdf": {
                                "relative_path": "notes.pdf",
                                "size_bytes": len(b"%PDF-1.4 test"),
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            resp3 = client.get("/api/sources")
            assert resp3.status_code == 200
            assert called == [Path("data/raw")]
    finally:
        app.dependency_overrides.clear()


def test_multi_payout_aggregation_approver_and_violating_sql_row() -> None:
    from core.agents.investigation.answer_composer import compose_answer

    evidence_by_id = {
        "emp-1": {
            "evidence_id": "emp-1",
            "source_type": "SQL",
            "citation": "[SQL: employees:EMP-801]",
            "content": "emp_id=EMP-801, name=Priya Nair, email=priya.nair@example.test",
        },
        "pay-1": {
            "evidence_id": "pay-1",
            "source_type": "SQL",
            "citation": "[SQL: payouts:PAY-701]",
            "content": "payout_id=PAY-701, creator_id=CR-801, gross_inr=800000, fee_inr=80000, net_inr=720000, approved_by=EMP-801, paid_at=2026-11-17T14:30:00Z",
        },
        "pay-2": {
            "evidence_id": "pay-2",
            "source_type": "SQL",
            "citation": "[SQL: payouts:PAY-702]",
            "content": "payout_id=PAY-702, creator_id=CR-802, gross_inr=385000, fee_inr=38500, net_inr=346500, approved_by=EMP-801, paid_at=2026-11-17T14:45:00Z",
        },
        "pay-3": {
            "evidence_id": "pay-3",
            "source_type": "SQL",
            "citation": "[SQL: payouts:PAY-703]",
            "content": "payout_id=PAY-703, creator_id=CR-803, gross_inr=300000, fee_inr=30000, net_inr=270000, approved_by=EMP-801, paid_at=2026-11-17T15:00:00Z",
        },
        "cr-2": {
            "evidence_id": "cr-2",
            "source_type": "SQL",
            "citation": "[SQL: creators:CR-802]",
            "content": "creator_id=CR-802, handle=BetaStream, watch_hours_q3=8750, kyc_status=VERIFIED",
        },
        "doc-1": {
            "evidence_id": "doc-1",
            "source_type": "DOC",
            "citation": "[DOC: Policy.pdf#p3]",
            "content": "Audits confirm that watch_hours_q3 >= 10000 before payout release.",
        },
    }
    da, _pc, _tl, _cov = compose_answer(
        question="Who approved the payouts, how much left the company, and what controls failed?",
        evidence_by_id=evidence_by_id,
        primary_entities=["CR-802", "PAY-701", "PAY-702", "PAY-703", "EMP-801"],
    )
    amt_item = next(it for it in da.headline if it.label == "Amount")
    assert "14,85,000" in amt_item.value
    assert "13,36,500" in amt_item.value
    assert "[SQL: payouts:PAY-701]" in amt_item.citations
    assert "[SQL: payouts:PAY-702]" in amt_item.citations
    assert "[SQL: payouts:PAY-703]" in amt_item.citations

    app_item = next(it for it in da.headline if it.label == "Approval")
    assert "Priya Nair (EMP-801)" in app_item.value
    assert "PAY-702" not in app_item.value

    viol_item = next(it for it in da.headline if it.label == "Policy / control violation")
    assert "[SQL: creators:CR-802]" in viol_item.citations
    assert "[SQL: employees:EMP-801]" not in viol_item.citations
