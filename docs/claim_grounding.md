# Claim Extraction and Evidence Grounding (Stage 5)

This guide explains RagQuest's Stage 5 grounding layer (`core/agents/grounding/`), which verifies that factual statements in an LLM answer are traceable to retrieved `Evidence` items.

## 1. What a Claim Is & Why Extraction Is Needed

A **claim** is a single, atomic factual statement (for example: *"Allocated $140,000 to Northstar Media under cost center CC-402."*).

Even when an LLM is instructed to stay grounded, a multi-sentence answer can mix well-supported facts with unsupported assumptions. Extracting atomic claims lets us inspect each statement individually against the retrieved evidence instead of trusting the whole answer blindly.

## 2. Grounding Statuses

Each extracted `Claim` (`core/agents/grounding/models.py`) is assigned one of four `GroundingStatus` values:

- **`SUPPORTED`**: Directly backed by one or more retrieved `Evidence` items (including exact numbers, dates, and entities).
- **`PARTIALLY_SUPPORTED`**: Part of the claim is backed by evidence, but a detail, scope, or qualifier is missing or ambiguous.
- **`UNSUPPORTED`**: No retrieved evidence backs the claim (presented only as an evidence gap, never as an established fact).
- **`CONFLICTING`**: Retrieved evidence items contradict the claim or disagree with each other.

## 3. How the Grounding Engine Works

`GroundingEngine` (`core/agents/grounding/grounding_engine.py`) runs four steps:

1. **Claim extraction (`claim_extractor.py`):** Uses `get_llm(task="reasoning")` with structured output (and JSON fallback) to split the answer into atomic claims while preserving numbers, dates, names, and inline citations, and excluding filler/headings.
2. **Evidence matching (`evidence_matcher.py`):** Matches each claim strictly against the `Evidence` items already retrieved in the workflow—using inline citation/ID matches plus non-stopword and numeric overlap—preserving original `evidence_id` and `citation` values.
3. **Grounding assessment (`grounding_engine.py`):** Evaluates candidate evidence with strict rules (numbers and dates must match, correlation is not causation, keyword overlap alone is insufficient). Any `evidence_id` not present in the candidate list is stripped. Claims with no matching candidates are marked `UNSUPPORTED` deterministically.
4. **Grounded answer construction (`answer_builder.py`):** Formats the final answer into clear sections (**Verified Findings**, **Partially Supported (Qualified)**, **Conflicting Evidence**, and **Unverified / Evidence Gaps**) and populates `evidence_gaps` and `unresolved_claims`.

## 4. LangGraph Q&A Integration

Stage 5 plugs into the Stage 3 `StateGraph` (`core/agents/qa_graph.py`) right after `check_citations` and before `finalize`:

```text
synthesize_answer → check_citations → ground_claims → finalize → END
```

If grounding fails (for example, malformed LLM output), `ground_claims` preserves the synthesized answer, adds a clear notice that the answer could not be fully grounded, and records a warning instead of crashing or fabricating verification.

## 5. Example: Before and After Grounding

**Original Answer:**
> Allocated $140,000 to Northstar Media [Q3_Marketing_Budget_Draft.pdf#page=2]. The CEO personally approved the wire transfer.

**After Grounding (`GroundedAnswer.final_answer`):**
> **Verified Findings:**
> - Allocated $140,000 to Northstar Media. [Q3_Marketing_Budget_Draft.pdf#page=2]
>
> **Unverified / Evidence Gaps:**
> - The CEO personally approved the wire transfer. *(Not established by retrieved evidence: No matching retrieved evidence was found for this claim.)*

## 6. Ownership Boundaries (Developers A & B)

- **Developer A** still owns document/email/Slack ingestion, embeddings, Qdrant, BM25, and retrieval.
- **Developer B** still owns SQL/DuckDB, logs, entity resolution, timelines, `EvidenceStore`, and formal `verify_claims(claims, store)` citation verification.
- **Developer C** owns LLM orchestration, claim extraction, claim-to-evidence grounding assessment, and grounded answer construction.
