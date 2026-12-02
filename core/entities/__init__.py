"""Deterministic entity resolution and cross-source UTC timeline package (Division 4)."""

from core.entities.resolve import (
    EntityCandidate,
    EntityResolutionResult,
    RelatedEntityLink,
    StructuredDataIndex,
    build_structured_data_index,
    resolve_entity_records,
)
from core.entities.timeline import (
    TimelineBuildResult,
    TimelineEvent,
    build_entity_timeline,
)

__all__ = [
    "EntityCandidate",
    "EntityResolutionResult",
    "RelatedEntityLink",
    "StructuredDataIndex",
    "TimelineBuildResult",
    "TimelineEvent",
    "build_entity_timeline",
    "build_structured_data_index",
    "resolve_entity_records",
]
