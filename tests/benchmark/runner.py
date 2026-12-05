"""End-to-end real-mode benchmark runner for RagQuest (Phase 0)."""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import statistics
import time
from pathlib import Path
from typing import Any

import yaml

from core.agents.investigation.config import (
    InvestigationConfig,
    investigation_recursion_limit,
    load_investigation_config,
)
from core.agents.investigation.graph import build_investigation_graph
from core.agents.tool_registry import create_integrated_registry
from core.llm.audit import get_current_audit_tracker, llm_audit_scope

ANSWER_KEY_PATH = Path(__file__).with_name("answer_key.yaml")


def load_answer_key(path: Path = ANSWER_KEY_PATH) -> list[dict[str, Any]]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return list(data.get("questions") or [])


def _answer_text_from_report(report: dict[str, Any]) -> str:
    parts: list[str] = [
        str(report.get("executive_summary") or ""),
        str(report.get("grounded_conclusion") or ""),
    ]
    da = report.get("direct_answer")
    if isinstance(da, dict):
        parts.append(str(da.get("summary") or ""))
        for key in ("headline", "items"):
            for it in da.get(key) or []:
                if isinstance(it, dict):
                    parts.append(f"{it.get('label', '')}: {it.get('value', '')} {' '.join(it.get('citations') or [])}")
        for sup in da.get("supporting") or []:
            if isinstance(sup, dict):
                parts.append(f"{sup.get('text', '')} {' '.join(sup.get('citations') or [])}")
        for pc in da.get("policy_checks") or []:
            parts.append(str(pc))
    for tl in report.get("timeline") or []:
        if isinstance(tl, dict):
            parts.append(f"{tl.get('ts', '')} {tl.get('event', '')} {tl.get('citation', '')}")
    return "\n".join(p for p in parts if p)


def score_report(report: dict[str, Any], key_entry: dict[str, Any]) -> dict[str, Any]:
    answer_text = _answer_text_from_report(report)
    answer_low = answer_text.lower()

    expected_facts: list[list[str]] = list(key_entry.get("expected_facts") or [])
    matched_facts = 0
    missing_facts: list[str] = []
    for alts in expected_facts:
        if any(str(a).lower() in answer_low for a in alts):
            matched_facts += 1
        else:
            missing_facts.append(str(alts[0]))
    fact_acc = matched_facts / len(expected_facts) if expected_facts else 1.0

    evidence = list(report.get("evidence") or [])
    expected_cits: list[dict[str, Any]] = list(key_entry.get("expected_citations") or [])
    matched_cits = 0
    missing_cits: list[str] = []
    for spec in expected_cits:
        pat = re.compile(str(spec.get("pattern") or ""), re.I)
        claim_any = [str(c).lower() for c in (spec.get("claim_any") or [])]
        in_answer = bool(pat.search(answer_text))
        resolved = False
        for ev in evidence:
            cit = str(ev.get("citation") or "")
            if not pat.search(cit):
                continue
            ev_txt = f"{cit} {ev.get('content') or ''} {ev.get('text') or ''}".lower()
            if not claim_any or any(c in ev_txt for c in claim_any):
                resolved = True
                break
        if in_answer and resolved:
            matched_cits += 1
        else:
            missing_cits.append(str(spec.get("pattern") or ""))
    cit_acc = matched_cits / len(expected_cits) if expected_cits else 1.0
    combined = round((fact_acc + cit_acc) / 2.0, 4)
    return {
        "fact_accuracy": round(fact_acc, 4),
        "citation_accuracy": round(cit_acc, 4),
        "accuracy_score": combined,
        "matched_facts": matched_facts,
        "total_facts": len(expected_facts),
        "matched_citations": matched_cits,
        "total_citations": len(expected_cits),
        "missing_facts": missing_facts,
        "missing_citations": missing_cits,
    }


async def run_single_question(
    entry: dict[str, Any],
    *,
    max_iterations: int | None = None,
    max_tool_calls: int | None = None,
) -> dict[str, Any]:
    cfg = load_investigation_config()
    if max_iterations is not None:
        cfg.max_iterations = max_iterations
    if max_tool_calls is not None:
        cfg.max_tool_calls = max_tool_calls

    registry = create_integrated_registry(mode="real", load_env=True)
    compiled = build_investigation_graph(registry=registry, config=cfg, mode="real")
    graph_config = {"recursion_limit": investigation_recursion_limit(cfg.max_iterations)}

    per_node_s: dict[str, float] = {}
    final_state: dict[str, Any] = {}
    t0 = time.perf_counter()

    with llm_audit_scope():
        t_node = time.perf_counter()
        async for update in compiled.astream(
            {"question": entry["question"]},
            config=graph_config,
            stream_mode="updates",
        ):
            now = time.perf_counter()
            if isinstance(update, dict):
                for node_name, node_payload in update.items():
                    dt = now - t_node
                    per_node_s[node_name] = round(per_node_s.get(node_name, 0.0) + dt, 3)
                    print(f"  [{entry['id']}] {node_name}: {dt:.2f}s", flush=True)
                    if isinstance(node_payload, dict):
                        final_state.update(node_payload)
            t_node = now
        total_s = round(time.perf_counter() - t0, 3)
        tracker = get_current_audit_tracker()
        usage = tracker.summarize() if tracker is not None else {}

    report = dict(final_state.get("final_report") or {})
    accuracy = score_report(report, entry)
    calls = list(usage.get("calls") or [])
    providers = sorted({str(c.get("provider") or "") for c in calls if c.get("provider")})
    models = sorted({str(c.get("model") or "") for c in calls if c.get("model")})
    retries = sum(1 for c in calls if not c.get("success"))
    return {
        "id": entry["id"],
        "question": entry["question"],
        "total_latency_s": total_s,
        "per_node_latency_s": per_node_s,
        "llm_calls": int(usage.get("total_calls", len(calls)) or 0),
        "tokens_in": int(usage.get("total_input_tokens", 0) or 0),
        "tokens_out": int(usage.get("total_output_tokens", 0) or 0),
        "providers": providers,
        "models": models,
        "retries": retries,
        "status": report.get("status", "unknown"),
        **accuracy,
    }


def run_benchmark(
    *,
    question_ids: set[str] | None = None,
    max_iterations: int | None = None,
    max_tool_calls: int | None = None,
    out_path: Path | None = None,
) -> dict[str, Any]:
    entries = load_answer_key()
    if question_ids:
        entries = [e for e in entries if e["id"] in question_ids]
    results: list[dict[str, Any]] = []
    for entry in entries:
        res = asyncio.run(
            run_single_question(
                entry,
                max_iterations=max_iterations,
                max_tool_calls=max_tool_calls,
            )
        )
        results.append(res)
        print(
            f"[{res['id']}] {res['total_latency_s']:.1f}s | acc={res['accuracy_score']:.2f} "
            f"(facts={res['matched_facts']}/{res['total_facts']}, cits={res['matched_citations']}/{res['total_citations']}) "
            f"| calls={res['llm_calls']} | {','.join(res['providers'])}/{','.join(res['models'])}",
            flush=True,
        )
        if out_path is not None:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps({"results": results}, indent=2), encoding="utf-8")

    latencies = [r["total_latency_s"] for r in results]
    p50 = round(statistics.median(latencies), 2) if latencies else 0.0
    p95 = round(sorted(latencies)[max(0, int(0.95 * (len(latencies) - 1)))], 2) if latencies else 0.0

    # Aggregate slowest nodes across all runs
    node_totals: dict[str, float] = {}
    for r in results:
        for node, sec in r["per_node_latency_s"].items():
            node_totals[node] = round(node_totals.get(node, 0.0) + sec, 2)
    slowest_nodes = sorted(node_totals.items(), key=lambda kv: kv[1], reverse=True)[:10]

    summary = {
        "p50_latency_s": p50,
        "p95_latency_s": p95,
        "avg_accuracy": round(sum(r["accuracy_score"] for r in results) / max(1, len(results)), 4),
        "slowest_nodes_s": slowest_nodes,
        "results": results,
    }
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Run RagQuest real-mode benchmark.")
    parser.add_argument("--questions", default="", help="Comma-separated question IDs (e.g. Q1,Q2)")
    parser.add_argument("--max-iterations", type=int, default=None)
    parser.add_argument("--max-tool-calls", type=int, default=None)
    parser.add_argument("--out", default="tests/benchmark/baseline.json")
    args = parser.parse_args()
    qids = {q.strip().upper() for q in args.questions.split(",") if q.strip()} or None
    summary = run_benchmark(
        question_ids=qids,
        max_iterations=args.max_iterations,
        max_tool_calls=args.max_tool_calls,
        out_path=Path(args.out),
    )
    print(f"\np50={summary['p50_latency_s']}s | p95={summary['p95_latency_s']}s | avg_acc={summary['avg_accuracy']}")
    print("Top 10 slowest nodes (total s):", summary["slowest_nodes_s"])


if __name__ == "__main__":
    main()
