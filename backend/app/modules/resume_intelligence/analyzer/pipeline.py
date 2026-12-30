"""LLM-извлечение фактов: чанки → провайдер → evidence binding → gating → дедуп.

extract_facts — чистая оркестрация без БД (аналитика); персистентность — persist.py.
Никогда не бросает LLMError наружу: неудача цепочки фиксируется в llm_error,
решение «failed vs parsed» принимает вызывающий (STAGE_2_PLAN §4.3).
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import cast

import structlog

from app.llm.client import LLMClient
from app.llm.errors import LLMError
from app.llm.prompt_loader import EXTRACTION_PROMPT_NAME, load_prompt
from app.llm.schemas import FactsExtraction
from app.modules.resume_intelligence.analyzer.chunks import Chunk, plan_chunks
from app.modules.resume_intelligence.analyzer.dedup import NewFact, canonical_key, merge_facts
from app.modules.resume_intelligence.analyzer.evidence import BoundFact, bind_evidence
from app.modules.resume_intelligence.analyzer.normalize import build_payload, fact_dates
from app.modules.resume_intelligence.analyzer.sanitize import sanitize_for_prompt
from app.modules.resume_intelligence.analyzer.skills import SkillCatalog

__all__ = [
    "CONFIDENCE_THRESHOLD",
    "LLM_ROLE",
    "ExtractedResult",
    "LLMCallRecord",
    "build_user_prompt",
    "extract_facts",
    "get_skills",
]

CONFIDENCE_THRESHOLD = 0.5  # STAGE_2_PLAN §4.6 (гипотеза; калибруется eval'ом)
LLM_ROLE = "extraction"

_LOGGER = structlog.get_logger("analyzer.pipeline")

_SKILLS: SkillCatalog | None = None
_SKILLS_LOADED = False


def get_skills() -> SkillCatalog | None:
    """Ленивый справочник навыков (модульный кеш). Ошибка загрузки → WARNING и None:
    факты без skill_id не теряются (STAGE_2_PLAN §4.5)."""
    global _SKILLS, _SKILLS_LOADED
    if not _SKILLS_LOADED:
        _SKILLS_LOADED = True
        try:
            _SKILLS = SkillCatalog.default()
        except ValueError as exc:
            _LOGGER.warning("skills_catalog_load_failed", error=str(exc))
            _SKILLS = None
    return _SKILLS


@dataclass(frozen=True)
class LLMCallRecord:
    """Одна строка ai_invocations."""

    provider: str
    model: str
    prompt_version: str
    tokens_in: int
    tokens_out: int
    cost_usd: Decimal
    latency_ms: int
    trace_id: str | None


@dataclass(frozen=True)
class ExtractedResult:
    facts: list[NewFact]  # прошли binding, gating, payload и дедуп
    rejected: dict[str, int] = field(default_factory=dict)
    llm_calls: list[LLMCallRecord] = field(default_factory=list)
    llm_error: LLMError | None = None
    truncated: bool = False


def build_user_prompt(chunk: Chunk) -> str:
    """Секция -> user-промпт: текст сантизируется (AI_DESIGN §8.2), секция — атрибут тега."""
    sanitized, _ = sanitize_for_prompt(chunk.text)
    return f'<resume section="{chunk.section}">\n{sanitized}\n</resume>'


async def extract_facts(
    llm: LLMClient,
    *,
    sections: Sequence[tuple[str, str]],
    resume_id: uuid.UUID,
    catalog: SkillCatalog | None = None,
    trace_id: str | None = None,
) -> ExtractedResult:
    """Чанки -> LLM (вызов на чанк) -> bind_evidence -> gate -> payload -> merge.

    trace_id — родительский трейс resume.parse (S2.6); пробрасывается в LLM-вызовы."""
    if catalog is None:
        catalog = get_skills()
    prompt = load_prompt(EXTRACTION_PROMPT_NAME)
    full_text = "\n".join(text for _name, text in sections)
    rejected: dict[str, int] = {}
    llm_calls: list[LLMCallRecord] = []
    candidates: list[NewFact] = []
    llm_error: LLMError | None = None
    truncated = False

    for chunk in plan_chunks(sections):
        sanitized, was_truncated = sanitize_for_prompt(chunk.text)
        truncated = truncated or was_truncated
        user_prompt = f'<resume section="{chunk.section}">\n{sanitized}\n</resume>'
        try:
            completion = await llm.complete(
                role=LLM_ROLE,
                system=prompt.system,
                user=user_prompt,
                response_schema=FactsExtraction,
                prompt_version=prompt.name,
                trace_id=trace_id,
            )
        except LLMError as exc:
            llm_error = exc  # факты до сбоя отбрасываются (частичный результат не пишется)
            break
        llm_calls.append(
            LLMCallRecord(
                provider=completion.provider,
                model=completion.model,
                prompt_version=prompt.name,
                tokens_in=completion.usage.tokens_in,
                tokens_out=completion.usage.tokens_out,
                cost_usd=completion.cost_usd,
                latency_ms=completion.latency_ms,
                trace_id=completion.trace_id,
            )
        )
        extraction = cast(FactsExtraction, completion.parsed)
        bound_result = bind_evidence(
            extraction.facts, full_text=full_text, section=chunk.section, catalog=catalog
        )
        for rejection in bound_result.rejected:
            rejected[rejection.reason] = rejected.get(rejection.reason, 0) + 1
        for bound_fact in bound_result.accepted:
            new_fact = _to_new_fact(
                bound_fact, resume_id=resume_id, rejected=rejected, catalog=catalog
            )
            if new_fact is not None:
                candidates.append(new_fact)

    merge = merge_facts(candidates, [])
    rejected["duplicate"] = rejected.get("duplicate", 0) + merge.duplicates_dropped
    return ExtractedResult(
        facts=merge.to_insert,
        rejected=rejected,
        llm_calls=llm_calls,
        llm_error=llm_error,
        truncated=truncated,
    )


def _to_new_fact(
    bound: BoundFact,
    *,
    resume_id: uuid.UUID,
    rejected: dict[str, int],
    catalog: SkillCatalog | None,
) -> NewFact | None:
    """confidence-gate -> build_payload -> canonical_key; отбраковка — в счётчики."""
    if bound.confidence < CONFIDENCE_THRESHOLD:
        rejected["low_confidence"] = rejected.get("low_confidence", 0) + 1
        return None
    try:
        payload = build_payload(bound.fact_type, bound.raw_payload, catalog)
    except ValueError:
        rejected["invalid_payload"] = rejected.get("invalid_payload", 0) + 1
        return None
    valid_from, valid_to = fact_dates(bound.fact_type, payload)
    return NewFact(
        canonical_key=canonical_key(bound.fact_type, payload),
        fact_type=bound.fact_type,
        payload=payload,
        confidence=bound.confidence,
        evidence=[{"resume_id": str(resume_id), "quote": bound.quote, "section": bound.section}],
        valid_from=valid_from,
        valid_to=valid_to,
    )
