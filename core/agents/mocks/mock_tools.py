"""Deterministic mock implementations for Stage 2 tool development."""

from __future__ import annotations

from typing import Any

from core.agents.tool_models import Evidence, ToolResult

_SIMULATED_META = {"simulated": True}


def mock_search_documents(
    query: str,
    k: int = 8,
    filters: dict[str, Any] | None = None,
) -> ToolResult:
    """Simulated document retrieval returning fictional evidence items."""
    items = [
        Evidence(
            evidence_id="mock-doc-001",
            source_type="document",
            source_id="Q3_Marketing_Budget_Draft.pdf",
            content=(
                f"[SIMULATED] Excerpt matching '{query}': Allocated $140,000 to vendor "
                "Northstar Media under cost center CC-402."
            ),
            citation="[DOC: Q3_Marketing_Budget_Draft.pdf#p2]",
            metadata={**_SIMULATED_META, "score": 0.91, "filters": filters or {}},
        ),
        Evidence(
            evidence_id="mock-doc-002",
            source_type="document",
            source_id="Vendor_Onboarding_Policy.md",
            content=(
                f"[SIMULATED] Excerpt matching '{query}': Invoices above $50,000 require "
                "dual sign-off from Finance and Legal."
            ),
            citation="[DOC: Vendor_Onboarding_Policy.md#s3]",
            metadata={**_SIMULATED_META, "score": 0.84, "filters": filters or {}},
        ),
    ][:k]

    return ToolResult(
        success=True,
        data={"query": query, "returned": len(items), "filters": filters or {}},
        evidence=items,
        metadata={**_SIMULATED_META},
    )


def mock_search_comms(
    query: str,
    k: int = 8,
    filters: dict[str, Any] | None = None,
) -> ToolResult:
    """Simulated Slack and email search returning fictional communications evidence."""
    items = [
        Evidence(
            evidence_id="mock-comm-001",
            source_type="slack",
            source_id="slack:#finance-approvals:1731200000",
            content=(
                f"[SIMULATED] @alex.chen (Slack #finance-approvals): Matched '{query}' — "
                "holding Northstar Media PO pending secondary CFO review."
            ),
            citation="[SLACK: SL-MOCK-001]",
            metadata={**_SIMULATED_META, "channel": "#finance-approvals", "filters": filters or {}},
        ),
        Evidence(
            evidence_id="mock-comm-002",
            source_type="email",
            source_id="email:msg-8841",
            content=(
                f"[SIMULATED] Subject: Re: {query} — Finance flagged duplicate invoice "
                "INV-2026-0912 for manual verification."
            ),
            citation="[EMAIL: EM-MOCK-001]",
            metadata={**_SIMULATED_META, "sender": "audit@example.invalid"},
        ),
    ][:k]

    return ToolResult(
        success=True,
        data={"query": query, "returned": len(items), "filters": filters or {}},
        evidence=items,
        metadata={**_SIMULATED_META},
    )


def mock_get_source_catalog() -> ToolResult:
    """Simulated source catalog listing fictional indexed corpora."""
    catalog = [
        {"source_id": "Q3_Marketing_Budget_Draft.pdf", "source_type": "document", "chunks": 18},
        {"source_id": "Vendor_Onboarding_Policy.md", "source_type": "document", "chunks": 9},
        {"source_id": "slack:#finance-approvals", "source_type": "slack", "messages": 42},
        {"source_id": "email:finance-inbox", "source_type": "email", "messages": 27},
    ]
    return ToolResult(
        success=True,
        data={"sources": catalog, "total_sources": len(catalog)},
        evidence=[],
        metadata={**_SIMULATED_META},
    )


def mock_query_sql(question: str, max_rows: int = 200, use_llm: bool = True) -> ToolResult:
    """Simulated NL-to-SQL execution returning fictional tabular records."""
    rows = [
        {
            "vendor_id": "V-104",
            "vendor_name": "Northstar Media (Simulated)",
            "amount_usd": 62500.0,
            "status": "PENDING_REVIEW",
        },
        {
            "vendor_id": "V-209",
            "vendor_name": "Summit Analytics (Simulated)",
            "amount_usd": 18400.0,
            "status": "APPROVED",
        },
    ][:max_rows]
    generated_sql = "SELECT vendor_id, vendor_name, amount_usd, status FROM invoices LIMIT 200;"

    evidence = [
        Evidence(
            evidence_id="mock-sql-001",
            source_type="sql",
            source_id="duckdb:invoices",
            content=f"[SIMULATED] Query for '{question}' returned {len(rows)} row(s).",
            citation="[SQL: invoices:V-104]",
            metadata={**_SIMULATED_META},
        )
    ]
    return ToolResult(
        success=True,
        data={"question": question, "generated_sql": generated_sql, "rows": rows},
        evidence=evidence,
        metadata={**_SIMULATED_META, "row_count": len(rows)},
    )


def mock_run_validated_sql(sql: str) -> ToolResult:
    """Simulated validated SQL execution returning fictional rows."""
    rows = [
        {"record_id": "INV-9001", "department": "Marketing", "amount_usd": 62500.0},
    ]
    evidence = [
        Evidence(
            evidence_id="mock-sql-002",
            source_type="sql",
            source_id="duckdb:validated_query",
            content=f"[SIMULATED] Executed validated SQL ({len(rows)} row returned).",
            citation="[SQL: invoices:INV-9001]",
            metadata={**_SIMULATED_META},
        )
    ]
    return ToolResult(
        success=True,
        data={"sql": sql, "rows": rows},
        evidence=evidence,
        metadata={**_SIMULATED_META, "row_count": len(rows)},
    )


def mock_search_logs(
    query: str,
    filters: dict[str, Any] | None = None,
    limit: int = 50,
) -> ToolResult:
    """Simulated log search returning fictional audit log events."""
    logs = [
        {
            "timestamp": "2026-11-10T09:12:04Z",
            "level": "WARN",
            "service": "approval-gateway",
            "message": f"[SIMULATED] Matched '{query}': PO-4419 flagged for dual sign-off.",
        }
    ][:limit]
    evidence = [
        Evidence(
            evidence_id="mock-log-001",
            source_type="log",
            source_id="logs:approval-gateway",
            content=logs[0]["message"],
            citation="[LOG: approval-gateway.log:14]",
            metadata={**_SIMULATED_META, "filters": filters or {}},
        )
    ]
    return ToolResult(
        success=True,
        data={"query": query, "logs": logs, "filters": filters or {}},
        evidence=evidence,
        metadata={**_SIMULATED_META},
    )


def mock_resolve_entity(name_or_id: str) -> ToolResult:
    """Simulated entity resolution returning a fictional canonical entity."""
    entity = {
        "entity_id": "ENT-MOCK-001",
        "canonical_name": f"{name_or_id} (Simulated Entity)",
        "entity_type": "organization",
        "aliases": [name_or_id, "N. Media LLC (Simulated)"],
        "confidence": 0.95,
    }
    evidence = [
        Evidence(
            evidence_id="mock-ent-001",
            source_type="entity",
            source_id="entity:ENT-MOCK-001",
            content=f"[SIMULATED] Resolved '{name_or_id}' to {entity['canonical_name']}.",
            citation="[SQL: entities:ENT-MOCK-001]",
            metadata={**_SIMULATED_META},
        )
    ]
    return ToolResult(
        success=True,
        data={"entity": entity},
        evidence=evidence,
        metadata={**_SIMULATED_META},
    )


def mock_build_timeline(
    entity_ids: list[str],
    start: str | None = None,
    end: str | None = None,
) -> ToolResult:
    """Simulated timeline builder returning fictional chronological events."""
    events = [
        {
            "timestamp": start or "2026-11-09T14:00:00Z",
            "entity_ids": entity_ids,
            "summary": "[SIMULATED] Invoice INV-2026-0912 submitted by vendor.",
            "source_ref": "mock-doc-001",
        },
        {
            "timestamp": end or "2026-11-10T09:15:00Z",
            "entity_ids": entity_ids,
            "summary": "[SIMULATED] Finance paused disbursement pending secondary review.",
            "source_ref": "mock-comm-001",
        },
    ]
    evidence = [
        Evidence(
            evidence_id="mock-tl-001",
            source_type="timeline",
            source_id=f"timeline:{','.join(entity_ids)}",
            content=f"[SIMULATED] Constructed {len(events)} timeline events for {entity_ids}.",
            citation="[SLACK: SL-MOCK-002]",
            metadata={**_SIMULATED_META, "start": start, "end": end},
        )
    ]
    return ToolResult(
        success=True,
        data={"entity_ids": entity_ids, "events": events},
        evidence=evidence,
        metadata={**_SIMULATED_META},
    )


def mock_get_schema_cards() -> ToolResult:
    """Simulated schema card discovery listing fictional database tables."""
    cards = [
        {
            "table": "invoices",
            "description": "[SIMULATED] Vendor invoice ledger",
            "columns": ["invoice_id", "vendor_id", "vendor_name", "amount_usd", "status"],
        },
        {
            "table": "audit_logs",
            "description": "[SIMULATED] System approval and access events",
            "columns": ["timestamp", "level", "service", "actor_id", "message"],
        },
    ]
    return ToolResult(
        success=True,
        data={"schema_cards": cards},
        evidence=[],
        metadata={**_SIMULATED_META},
    )


def mock_verify_claims(claims: list[Any], store: Any) -> ToolResult:
    """Simulated claim verification returning fictional support statuses."""
    results = []
    for idx, claim in enumerate(claims, start=1):
        results.append(
            {
                "claim_index": idx,
                "claim": claim,
                "verdict": "SIMULATED_SUPPORTED",
                "supporting_evidence_ids": ["mock-doc-001"],
            }
        )
    return ToolResult(
        success=True,
        data={
            "verified_claims": results,
            "store_provided": store is not None,
        },
        evidence=[],
        metadata={**_SIMULATED_META},
    )
