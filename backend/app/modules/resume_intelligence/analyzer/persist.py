"""Персистентность результата extraction — ОДНА итоговая транзакция (STAGE_2_PLAN §4.3).

Порядок: supersede старых draft этого резюме -> merge с существующими (draft|confirmed)
-> INSERT новых draft -> evidence-обновления -> superseded_by-обратная связь ->
ai_invocations -> аудит resume.parsed -> статус parsed. Коммитит вызывающий:
факты не появляются частично.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.llm.invocations import record_invocation
from app.modules.identity.api.audit import append_audit
from app.modules.resume_intelligence import repository
from app.modules.resume_intelligence.analyzer.dedup import (
    ExistingFact,
    canonical_key,
    merge_facts,
)
from app.modules.resume_intelligence.analyzer.pipeline import ExtractedResult
from app.modules.resume_intelligence.models import Resume

__all__ = ["ApplyStats", "apply_extraction"]

_DRAFT_STATUSES = ("draft", "confirmed")


@dataclass(frozen=True)
class ApplyStats:
    drafts_created: int
    evidence_merged: int
    superseded: int
    rejected: dict[str, int]


async def apply_extraction(
    session: AsyncSession,
    *,
    resume: Resume,
    result: ExtractedResult,
    language: str | None = None,
) -> ApplyStats:
    """Записать факты/invocations/аудит и поставить статус parsed; commit — снаружи.

    language — определённый парсером язык документа (передаётся отдельно, §4.3 п.6).
    """
    superseded_rows = await repository.supersede_drafts_of_resume(session, resume_id=resume.id)
    existing_rows = await repository.list_facts(session, profile_id=resume.career_profile_id)
    existing: list[ExistingFact] = [
        ExistingFact(
            id=row.id,
            canonical_key=canonical_key(row.fact_type, dict(row.payload)),
            payload=dict(row.payload),
            evidence=list(row.evidence),
            status=row.status,
        )
        for row in existing_rows
        if row.status in _DRAFT_STATUSES
    ]

    merge = merge_facts(result.facts, existing)
    inserted_ids_by_key: dict[str, Any] = {}
    for fact in merge.to_insert:
        created = await repository.create_fact(
            session,
            user_id=resume.user_id,
            career_profile_id=resume.career_profile_id,
            resume_id=resume.id,
            fact_type=fact.fact_type,
            payload=fact.payload,
            evidence=fact.evidence,
            confidence=Decimal(str(fact.confidence)),
            source="llm_extraction",
            status="draft",
            verified=False,
            valid_from=fact.valid_from,
            valid_to=fact.valid_to,
        )
        inserted_ids_by_key[fact.canonical_key] = created.id

    # Обратная связь supersede: старым draft этого резюме, чей ключ совпал с новым
    # вставленным, проставляется superseded_by (STAGE_2_PLAN §4.3).
    for old in superseded_rows:
        replacement_id = inserted_ids_by_key.get(canonical_key(old.fact_type, dict(old.payload)))
        if replacement_id is not None:
            await repository.supersede_fact(session, old, replacement_id)

    evidence_merged = 0
    for fact_id, additions in merge.evidence_updates.items():
        row = await repository.get_fact_by_id(session, user_id=resume.user_id, fact_id=fact_id)
        if row is None:
            continue
        await repository.update_fact(session, row, evidence=list(row.evidence) + list(additions))
        evidence_merged += len(additions)

    for call in result.llm_calls:
        await record_invocation(
            session,
            user_id=resume.user_id,
            purpose="resume_parse",
            provider=call.provider,
            model=call.model,
            prompt_version=call.prompt_version,
            tokens_in=call.tokens_in,
            tokens_out=call.tokens_out,
            cost_usd=call.cost_usd,
            latency_ms=call.latency_ms,
            trace_id=call.trace_id,
        )

    await append_audit(
        session,
        user_id=resume.user_id,
        action="resume.parsed",
        resource_type="resume",
        resource_id=resume.id,
        context={
            "drafts": len(merge.to_insert),
            "merged": evidence_merged,
            "rejected": result.rejected,
        },
    )
    await repository.set_status(
        session, resume, "parsed", parsed_at=datetime.now(UTC), language=language
    )
    return ApplyStats(
        drafts_created=len(merge.to_insert),
        evidence_merged=evidence_merged,
        superseded=len(superseded_rows),
        rejected=result.rejected,
    )
