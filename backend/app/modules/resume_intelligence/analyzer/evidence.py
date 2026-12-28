"""Evidence binding (STAGE_2_PLAN §4.4): цитата обязана существовать и содержать сущность.

Оба шага — детерминированный код; LLM не оценивает собственные цитаты.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from app.modules.resume_intelligence.analyzer.skills import SkillCatalog
from app.modules.resume_intelligence.analyzer.text import normalize_for_match

if TYPE_CHECKING:
    from app.llm.schemas import ExtractedFact

__all__ = [
    "ENTITY_F1_THRESHOLD",
    "MIN_QUOTE_CHARS",
    "BindResult",
    "BoundFact",
    "Rejection",
    "bind_evidence",
    "entity_in_quote",
    "find_quote",
    "token_f1",
]

MIN_QUOTE_CHARS = 3
ENTITY_F1_THRESHOLD = 0.5


def _tokens(text: str) -> set[str]:
    return set(normalize_for_match(text).split())


def token_f1(a: str, b: str) -> float:
    """F1 по множествам слов; пустые множества дают 0.0."""
    tokens_a, tokens_b = _tokens(a), _tokens(b)
    if not tokens_a or not tokens_b:
        return 0.0
    overlap = len(tokens_a & tokens_b)
    if overlap == 0:
        return 0.0
    precision = overlap / len(tokens_a)
    recall = overlap / len(tokens_b)
    return 2.0 * precision * recall / (precision + recall)


def find_quote(quote: str, text: str) -> bool:
    """Шаг 1: цитата найдена в тексте (после нормализации; короче 3 символов — нет)."""
    normalized_quote = normalize_for_match(quote)
    if len(normalized_quote) < MIN_QUOTE_CHARS:
        return False
    return normalized_quote in normalize_for_match(text)


def _contains_entity(entity: str, quote: str) -> bool:
    entity_folded = entity.strip().casefold()
    if not entity_folded:
        return False
    quote_folded = quote.casefold()
    short_or_symbolic = (
        len(entity_folded) <= 3 or not entity_folded[0].isalnum() or not entity_folded[-1].isalnum()
    )
    if short_or_symbolic:
        pattern = rf"(?<!\w){re.escape(entity_folded)}(?!\w)"
        return re.search(pattern, quote_folded) is not None
    return entity_folded in quote_folded


def entity_in_quote(
    fact_type: str,
    payload: dict[str, Any],
    quote: str,
    catalog: SkillCatalog | None = None,
) -> bool:
    """Шаг 2: сущность факта обязана встретиться в цитате (подстрока/границы слов/F1)."""
    if fact_type == "skill":
        name = str(payload.get("skill", "")).strip()
        if catalog is not None:
            ref = catalog.lookup(name)
            if ref is not None:
                return any(_contains_entity(alias, quote) for alias in ref.aliases)
        return _contains_entity(name, quote)

    if fact_type == "experience":
        company = str(payload.get("company", ""))
        title = str(payload.get("title", ""))
        if _contains_entity(company, quote) or _contains_entity(title, quote):
            return True
        return token_f1(f"{company} {title}", quote) >= ENTITY_F1_THRESHOLD

    if fact_type == "project":
        name = str(payload.get("name", ""))
        if _contains_entity(name, quote):
            return True
        return token_f1(name, quote) >= ENTITY_F1_THRESHOLD

    if fact_type == "education":
        institution = str(payload.get("institution", ""))
        program = str(payload.get("program", ""))
        if _contains_entity(institution, quote) or _contains_entity(program, quote):
            return True
        return token_f1(f"{institution} {program}", quote) >= ENTITY_F1_THRESHOLD

    return False


@dataclass(frozen=True)
class BoundFact:
    """Факт, прошедший оба шага привязки; section берётся из аргумента, не от LLM."""

    fact_type: str
    raw_payload: dict[str, Any]
    quote: str
    section: str
    confidence: float


@dataclass(frozen=True)
class Rejection:
    """Отбраковка: no_quote | evidence_mismatch; detail — для логов, без PII."""

    reason: str
    fact_type: str
    detail: str


@dataclass(frozen=True)
class BindResult:
    accepted: list[BoundFact]
    rejected: list[Rejection]


def bind_evidence(
    facts: Iterable["ExtractedFact"],
    *,
    full_text: str,
    section: str,
    catalog: SkillCatalog | None = None,
) -> BindResult:
    """Цитата найдена в тексте (иначе no_quote) + сущность в цитате (иначе evidence_mismatch)."""
    accepted: list[BoundFact] = []
    rejected: list[Rejection] = []
    for fact in facts:
        if not find_quote(fact.quote, full_text):
            rejected.append(Rejection("no_quote", fact.type, "quote not found in resume text"))
            continue
        if not entity_in_quote(fact.type, dict(fact.payload), fact.quote, catalog):
            rejected.append(
                Rejection("evidence_mismatch", fact.type, "fact entity missing from quote")
            )
            continue
        accepted.append(
            BoundFact(
                fact_type=fact.type,
                raw_payload=dict(fact.payload),
                quote=fact.quote,
                section=section,
                confidence=fact.confidence,
            )
        )
    return BindResult(accepted=accepted, rejected=rejected)
