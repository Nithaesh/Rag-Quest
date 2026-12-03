"""Quota-aware, priority-preserving evidence store for Stage 6 investigations."""

from __future__ import annotations

import os
from typing import Any

DEFAULT_SOURCE_QUOTAS: dict[str, int] = {
    "SQL": 30,
    "DOC": 20,
    "EMAIL": 12,
    "SLACK": 12,
    "LOG": 12,
}


def _normalize_source_type(raw: str | None) -> str:
    st = (raw or "DOC").strip().upper()
    if st in {"DOCUMENT", "PDF", "DOCX", "MARKDOWN", "TEXT", "MD", "TXT", "DOC"}:
        return "DOC"
    if st in {"SQL", "DATABASE", "ENTITY", "TIMELINE"}:
        return "SQL"
    if st in {"EMAIL", "MAIL"}:
        return "EMAIL"
    if st in {"SLACK"}:
        return "SLACK"
    if st in {"LOG", "LOGS"}:
        return "LOG"
    return st or "DOC"


def load_source_quotas() -> dict[str, int]:
    """Load per-source_type quotas with optional ``INVESTIGATION_EVIDENCE_QUOTAS`` override."""
    quotas = dict(DEFAULT_SOURCE_QUOTAS)
    raw = os.getenv("INVESTIGATION_EVIDENCE_QUOTAS", "").strip()
    if raw:
        for pair in raw.split(","):
            if "=" in pair:
                k, v = pair.split("=", 1)
                try:
                    quotas[k.strip().upper()] = max(1, int(v.strip()))
                except ValueError:
                    continue
    return quotas


class EvidenceBook:
    """Bounded evidence store with per-source quotas, SQL pinning, and eviction tracking."""

    def __init__(
        self,
        *,
        quotas: dict[str, int] | None = None,
        global_cap: int = 120,
    ) -> None:
        self.quotas = quotas or load_source_quotas()
        self.global_cap = max(20, global_cap)
        self.items: dict[str, dict[str, Any]] = {}
        self.pinned_ids: set[str] = set()
        self.dropped: list[dict[str, Any]] = []

    def _effective_score(
        self, item: dict[str, Any], *, pinned: bool, pivot_ids: set[str] | None
    ) -> float:
        base = float(item.get("score") or 0.0)
        blob = f"{item.get('citation', '')} {item.get('content', '')}".upper()
        pivot_boost = 0.5 if (pivot_ids and any(pid in blob for pid in pivot_ids)) else 0.0
        pin_boost = 10.0 if pinned else 0.0
        return base + pivot_boost + pin_boost

    def add(
        self,
        raw_item: dict[str, Any],
        *,
        pinned: bool = False,
        pivot_ids: set[str] | None = None,
    ) -> bool:
        """Insert or score-replace an evidence item while never evicting pinned SQL rows."""
        eid = str(raw_item.get("evidence_id") or "").strip()
        if not eid:
            return False

        item = dict(raw_item)
        raw_content_check = str(item.get("content") or item.get("text") or "").strip()
        if raw_content_check.startswith("Grounded record from"):
            return False
        norm_type = _normalize_source_type(str(item.get("source_type") or ""))
        eff_score = self._effective_score(
            item, pinned=(pinned or norm_type == "SQL" and pinned), pivot_ids=pivot_ids
        )
        item["_norm_type"] = norm_type
        item["_eff_score"] = eff_score

        if eid in self.items:
            if pinned:
                self.pinned_ids.add(eid)
                self.items[eid]["_eff_score"] = max(
                    float(self.items[eid].get("_eff_score") or 0.0), eff_score
                )
            return False

        # Deduplicate by canonical citation, keeping the richest non-stub text
        cit = str(item.get("citation") or "").strip()
        if cit:
            new_content = str(item.get("content") or "").strip()
            new_is_stub = new_content.startswith("Grounded record from")
            for existing_id, existing_item in list(self.items.items()):
                if str(existing_item.get("citation") or "").strip() == cit:
                    old_content = str(existing_item.get("content") or "").strip()
                    old_is_stub = old_content.startswith("Grounded record from")
                    if (old_is_stub and not new_is_stub) or (
                        old_is_stub == new_is_stub and len(new_content) > len(old_content)
                    ):
                        was_pinned = existing_id in self.pinned_ids
                        self.items[existing_id] = {
                            **item,
                            "evidence_id": existing_id,
                            "_eff_score": max(
                                float(existing_item.get("_eff_score") or 0.0), eff_score
                            ),
                        }
                        if pinned or was_pinned:
                            self.pinned_ids.add(existing_id)
                    return False

        # Never evict SQL/structured-row evidence when pinned
        quota = self.quotas.get(norm_type, 12)
        same_type = [
            (k, v) for k, v in self.items.items() if v.get("_norm_type") == norm_type
        ]

        if len(same_type) >= quota and not (pinned and norm_type == "SQL"):
            evictable = [(k, v) for k, v in same_type if k not in self.pinned_ids]
            if not evictable:
                self.dropped.append(
                    {
                        "evidence_id": eid,
                        "source_type": norm_type,
                        "citation": item.get("citation", ""),
                        "reason": f"quota_full_all_pinned:{norm_type}",
                    }
                )
                return False
            victim_id, victim_item = min(
                evictable, key=lambda pair: float(pair[1].get("_eff_score") or 0.0)
            )
            victim_score = float(victim_item.get("_eff_score") or 0.0)
            if eff_score > victim_score or pinned:
                self.items.pop(victim_id, None)
                self.dropped.append(
                    {
                        "evidence_id": victim_id,
                        "source_type": norm_type,
                        "citation": victim_item.get("citation", ""),
                        "reason": f"quota_evicted_lowest_score:{norm_type}",
                    }
                )
            else:
                self.dropped.append(
                    {
                        "evidence_id": eid,
                        "source_type": norm_type,
                        "citation": item.get("citation", ""),
                        "reason": f"quota_full_lower_score:{norm_type}",
                    }
                )
                return False

        if len(self.items) >= self.global_cap and not pinned:
            evictable_all = [
                (k, v)
                for k, v in self.items.items()
                if k not in self.pinned_ids and v.get("_norm_type") != "SQL"
            ]
            if evictable_all:
                victim_id, victim_item = min(
                    evictable_all, key=lambda pair: float(pair[1].get("_eff_score") or 0.0)
                )
                self.items.pop(victim_id, None)
                self.dropped.append(
                    {
                        "evidence_id": victim_id,
                        "source_type": victim_item.get("_norm_type", ""),
                        "citation": victim_item.get("citation", ""),
                        "reason": "global_cap_evicted_lowest_score",
                    }
                )
            else:
                self.dropped.append(
                    {
                        "evidence_id": eid,
                        "source_type": norm_type,
                        "citation": item.get("citation", ""),
                        "reason": "global_cap_reached",
                    }
                )
                return False

        self.items[eid] = item
        if pinned:
            self.pinned_ids.add(eid)
        return True

    def counts_by_type(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for item in self.items.values():
            nt = str(item.get("_norm_type") or _normalize_source_type(item.get("source_type")))
            counts[nt] = counts.get(nt, 0) + 1
        return counts

    def pinned_records(self) -> list[dict[str, Any]]:
        return [self.items[eid] for eid in self.pinned_ids if eid in self.items]

    def export_evidence_map(self) -> dict[str, dict[str, Any]]:
        cleaned: dict[str, dict[str, Any]] = {}
        for eid, item in self.items.items():
            copy = {k: v for k, v in item.items() if not k.startswith("_")}
            cleaned[eid] = copy
        return cleaned

    @classmethod
    def from_state(
        cls,
        evidence_by_id: dict[str, dict[str, Any]],
        *,
        pinned_ids: list[str] | None = None,
        dropped: list[dict[str, Any]] | None = None,
        global_cap: int = 120,
    ) -> EvidenceBook:
        book = cls(global_cap=global_cap)
        pin_set = set(pinned_ids or [])
        for eid, item in (evidence_by_id or {}).items():
            copy = dict(item)
            copy["_norm_type"] = _normalize_source_type(str(copy.get("source_type") or ""))
            copy["_eff_score"] = float(copy.get("score") or 0.0) + (10.0 if eid in pin_set else 0.0)
            book.items[eid] = copy
        book.pinned_ids = {eid for eid in pin_set if eid in book.items}
        book.dropped = list(dropped or [])
        return book
