"""Дедуп и слияние фактов (STAGE_2_PLAN §4.6): canonical_key, merge_facts.

Чистые функции: БД не касается; существующий факт с тем же ключом (кроме rejected —
вызывающий их не передаёт) не перезаписывается, а получает новые evidence-элементы.
"""

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from app.modules.resume_intelligence.analyzer.normalize import company_norm
from app.modules.resume_intelligence.analyzer.text import normalize_for_match

__all__ = [
    "ExistingFact",
    "MergeOutcome",
    "NewFact",
    "canonical_key",
    "evidence_key",
    "merge_facts",
]


def canonical_key(fact_type: str, payload: Mapping[str, Any]) -> str:
    """Устойчивый к формулировкам ключ: компании/названия нормализуются, регистр не важен."""
    if fact_type == "skill":
        skill_id = payload.get("skill_id")
        if skill_id:
            return f"skill:{skill_id}"
        return f"skill:{normalize_for_match(str(payload.get('skill', '')))}"
    if fact_type == "experience":
        return (
            f"experience:{company_norm(str(payload.get('company', '')))}"
            f"|{normalize_for_match(str(payload.get('title', '')))}"
            f"|{payload.get('start') or ''}|{payload.get('end') or ''}"
        )
    if fact_type == "project":
        return f"project:{normalize_for_match(str(payload.get('name', '')))}"
    if fact_type == "education":
        return (
            f"education:{normalize_for_match(str(payload.get('institution', '')))}"
            f"|{normalize_for_match(str(payload.get('program') or ''))}"
        )
    raise ValueError(f"unknown fact_type: {fact_type}")


def evidence_key(item: Mapping[str, Any]) -> tuple[str, str]:
    """Ключ evidence-элемента: (resume_id, нормализованная цитата)."""
    return (str(item.get("resume_id", "")), normalize_for_match(str(item.get("quote", ""))))


@dataclass(frozen=True)
class NewFact:
    canonical_key: str
    fact_type: str
    payload: dict[str, Any]
    confidence: float
    evidence: list[dict[str, Any]]
    valid_from: date | None
    valid_to: date | None


@dataclass(frozen=True)
class ExistingFact:
    id: uuid.UUID
    canonical_key: str
    payload: dict[str, Any]
    evidence: list[dict[str, Any]]
    status: str


@dataclass
class MergeOutcome:
    to_insert: list[NewFact] = field(default_factory=list)
    evidence_updates: dict[uuid.UUID, list[dict[str, Any]]] = field(default_factory=dict)
    duplicates_dropped: int = 0


def merge_facts(new_facts: Sequence[NewFact], existing: Sequence[ExistingFact]) -> MergeOutcome:
    """Дубли -> evidence-дополнение существующего/первого в пачке; уникальные -> to_insert."""
    outcome = MergeOutcome()
    existing_by_key: dict[str, ExistingFact] = {}
    existing_evidence: dict[uuid.UUID, set[tuple[str, str]]] = {}
    for ex in existing:
        existing_by_key.setdefault(ex.canonical_key, ex)
        existing_evidence[ex.id] = {evidence_key(entry) for entry in ex.evidence}
    inserted_keys: dict[str, NewFact] = {}
    inserted_evidence: dict[str, set[tuple[str, str]]] = {}

    def _missing(source: NewFact, already: set[tuple[str, str]]) -> list[dict[str, Any]]:
        missing: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for item in source.evidence:
            key = evidence_key(item)
            if key in already or key in seen:
                continue
            seen.add(key)
            missing.append(item)
        return missing

    for fact in new_facts:
        key = fact.canonical_key
        existing_fact = existing_by_key.get(key)
        if existing_fact is not None:
            known_set = existing_evidence.setdefault(existing_fact.id, set())
            additions = _missing(fact, known_set)
            if additions:
                known_set.update(evidence_key(item) for item in additions)
                outcome.evidence_updates.setdefault(existing_fact.id, []).extend(additions)
            outcome.duplicates_dropped += 1
            continue

        first = inserted_keys.get(key)
        if first is not None:
            batch_set = inserted_evidence.setdefault(key, set())
            additions = _missing(fact, batch_set)
            if additions:
                batch_set.update(evidence_key(item) for item in additions)
                first.evidence.extend(additions)
            outcome.duplicates_dropped += 1
            continue

        outcome.to_insert.append(fact)
        inserted_keys[key] = fact
        inserted_evidence[key] = {evidence_key(item) for item in fact.evidence}
    return outcome
