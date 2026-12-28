"""Сервис фактов (S2.5a): list, ручное добавление, confirm/edit/reject (STAGE_2_PLAN §4.7).

Транзакция — запрос целиком (get_session, commit на успех): background-задач нет.
Оптимистичная блокировка: expectedUpdatedAt обязателен, несовпадение → 409.
"""

import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ConflictError, NotFoundError, ValidationError
from app.modules.career_profile import service as career_profile_service
from app.modules.identity.api.audit import append_audit
from app.modules.resume_intelligence import repository
from app.modules.resume_intelligence.analyzer.normalize import fact_dates
from app.modules.resume_intelligence.analyzer.pipeline import get_skills
from app.modules.resume_intelligence.fact_schemas import payload_to_api, validate_fact_payload
from app.modules.resume_intelligence.models import ProfileFact
from app.modules.resume_intelligence.service import decode_cursor, encode_cursor

__all__ = ["add_manual_fact", "apply_fact_action", "list_facts"]

FactAction = Literal["confirm", "edit", "reject"]


def _domain_error(detail: str) -> ValidationError:
    return ValidationError(message=None, code="domain_rule_violation", details={"reason": detail})


def _merged_payload(fact: ProfileFact, payload_edits: dict[str, Any] | None) -> dict[str, Any]:
    merged = {**payload_to_api(dict(fact.payload)), **(payload_edits or {})}
    return validate_fact_payload(fact.fact_type, merged, get_skills())


def _check_lock(fact: ProfileFact, expected_updated_at: datetime) -> None:
    if expected_updated_at.tzinfo is None:
        expected_updated_at = expected_updated_at.replace(tzinfo=UTC)
    if fact.updated_at is None or expected_updated_at != fact.updated_at:
        raise ConflictError(
            details={"currentUpdatedAt": fact.updated_at.isoformat() if fact.updated_at else None}
        )


async def _audit(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    action: str,
    fact_id: uuid.UUID,
    context: dict[str, Any],
) -> None:
    await append_audit(
        session,
        user_id=user_id,
        action=action,
        resource_type="fact",
        resource_id=fact_id,
        context=context,
    )


async def list_facts(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    profile_id: uuid.UUID,
    fact_type: str | None,
    status: str | None,
    limit: int,
    cursor: str | None,
) -> tuple[list[ProfileFact], str | None]:
    """Факты профиля владельца (keyset ASC); чужой профиль → 404; неактивный — 200 (Q-1)."""
    if (
        await career_profile_service.get_owned_profile_id(
            session, user_id=user_id, profile_id=profile_id
        )
        is None
    ):
        raise NotFoundError
    rows = await repository.list_facts_page(
        session,
        profile_id=profile_id,
        fact_type=fact_type,
        status=status,
        after=decode_cursor(cursor),
        limit=limit + 1,
    )
    next_cursor = None
    if len(rows) > limit:
        rows = rows[:limit]
        next_cursor = encode_cursor(rows[-1].created_at, rows[-1].id)
    return rows, next_cursor


async def add_manual_fact(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    profile_id: uuid.UUID,
    fact_type: str,
    payload_api: dict[str, Any],
) -> ProfileFact:
    """Ручной факт: source=user_input, сразу confirmed (человек внёс сам, §4.7)."""
    owned_profile_id = await career_profile_service.get_owned_profile_id(
        session, user_id=user_id, profile_id=profile_id
    )
    if owned_profile_id is None:
        raise NotFoundError
    payload = validate_fact_payload(fact_type, payload_api, get_skills())
    valid_from, valid_to = fact_dates(fact_type, payload)
    fact = await repository.create_fact(
        session,
        user_id=user_id,
        career_profile_id=owned_profile_id,
        resume_id=None,
        fact_type=fact_type,
        payload=payload,
        evidence=[],
        confidence=None,
        source="user_input",
        status="confirmed",
        verified=True,
        valid_from=valid_from,
        valid_to=valid_to,
    )
    await _audit(
        session,
        user_id=user_id,
        action="fact.added",
        fact_id=fact.id,
        context={"profileId": str(owned_profile_id)},
    )
    return fact


async def apply_fact_action(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    fact_id: uuid.UUID,
    action: FactAction,
    expected_updated_at: datetime,
    payload_edits: dict[str, Any] | None,
) -> ProfileFact:
    """confirm/edit/reject по переходам §4.7; возвращает факт-результат (при edit — новый)."""
    fact = await repository.get_fact_by_id(session, user_id=user_id, fact_id=fact_id)
    if fact is None:
        raise NotFoundError
    _check_lock(fact, expected_updated_at)
    if fact.status in ("rejected", "superseded"):
        raise _domain_error("fact is finalized")
    was_confirmed = fact.status == "confirmed"

    if action == "confirm":
        if fact.status != "draft":
            raise _domain_error("confirm is allowed from draft only")
        if payload_edits is not None:
            fact.payload = _merged_payload(fact, payload_edits)
        fact = await repository.update_fact(
            session, fact, status="confirmed", verified=True, verified_at=datetime.now(UTC)
        )
        await career_profile_service.bump_version(session, profile_id=fact.career_profile_id)
        await _audit(
            session,
            user_id=user_id,
            action="fact.confirmed",
            fact_id=fact.id,
            context={"factId": str(fact.id)},
        )
        return fact

    if action == "reject":
        fact = await repository.update_fact(session, fact, status="rejected")
        if was_confirmed:
            await career_profile_service.bump_version(session, profile_id=fact.career_profile_id)
        await _audit(
            session,
            user_id=user_id,
            action="fact.rejected",
            fact_id=fact.id,
            context={"factId": str(fact.id)},
        )
        return fact

    # edit: новый факт, старый → superseded (цепочка редактирования, §4.7)
    new_status = "confirmed" if was_confirmed else "draft"
    source = "merge" if fact.source == "llm_extraction" else fact.source
    now = datetime.now(UTC)
    new_payload = _merged_payload(fact, payload_edits)
    valid_from, valid_to = fact_dates(fact.fact_type, new_payload)
    created = await repository.create_fact(
        session,
        user_id=fact.user_id,
        career_profile_id=fact.career_profile_id,
        resume_id=fact.resume_id,
        fact_type=fact.fact_type,
        payload=new_payload,
        evidence=list(fact.evidence),
        confidence=fact.confidence,
        source=source,
        status=new_status,
        verified=was_confirmed,
        verified_at=now if was_confirmed else None,
        valid_from=valid_from,
        valid_to=valid_to,
    )
    await repository.supersede_fact(session, fact, created.id)
    if was_confirmed:
        await career_profile_service.bump_version(session, profile_id=created.career_profile_id)
    await _audit(
        session,
        user_id=user_id,
        action="fact.edited",
        fact_id=created.id,
        context={"factId": str(created.id)},
    )
    return created
