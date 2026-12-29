"""SQL-слой resume_intelligence: резюме и факты профиля (DATABASE §3.3).

Q-8 (delete_resume): confirmed-факты переживают удаление резюме —
перенос resume_id=NULL выполняется ДО DELETE (порядок операций, не схема).
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import and_, func, or_, select, tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.resume_intelligence.models import ProfileFact, Resume

__all__ = [
    "claim_reparse",
    "count_profile_dependencies",
    "create_fact",
    "create_resume",
    "delete_resume",
    "facts_summary",
    "get_by_checksum",
    "get_by_id",
    "get_fact_by_id",
    "list_facts",
    "list_facts_page",
    "list_resume_file_keys",
    "list_resumes",
    "list_resumes_page",
    "set_status",
    "supersede_drafts_of_resume",
    "supersede_fact",
    "update_fact",
]


# ---------- resumes ----------


async def get_by_id(
    session: AsyncSession, *, user_id: uuid.UUID, resume_id: uuid.UUID
) -> Resume | None:
    result = await session.execute(
        select(Resume).where(Resume.id == resume_id, Resume.user_id == user_id)
    )
    return result.scalar_one_or_none()


async def list_resumes(session: AsyncSession, user_id: uuid.UUID) -> list[Resume]:
    result = await session.execute(
        select(Resume).where(Resume.user_id == user_id).order_by(Resume.created_at.desc())
    )
    return list(result.scalars().all())


async def create_resume(session: AsyncSession, **fields: Any) -> Resume:
    resume = Resume(**fields)
    session.add(resume)
    await session.flush()
    return resume


async def delete_resume(session: AsyncSession, *, user_id: uuid.UUID, resume_id: uuid.UUID) -> int:
    """Удалить резюме; confirmed-факты переносятся (resume_id=NULL) до DELETE.

    Возвращает число перенесённых confirmed-фактов (для логов/audit).
    """
    transferred = await session.execute(
        update(ProfileFact)
        .where(
            ProfileFact.resume_id == resume_id,
            ProfileFact.status == "confirmed",
        )
        .values(resume_id=None)
    )
    transferred_count = int(getattr(transferred, "rowcount", 0) or 0)
    result = await session.execute(
        select(Resume).where(Resume.id == resume_id, Resume.user_id == user_id)
    )
    resume = result.scalar_one_or_none()
    if resume is None:
        return transferred_count
    await session.delete(resume)
    await session.flush()
    return transferred_count


# ---------- profile_facts ----------


async def get_fact_by_id(
    session: AsyncSession, *, user_id: uuid.UUID, fact_id: uuid.UUID
) -> ProfileFact | None:
    result = await session.execute(
        select(ProfileFact).where(ProfileFact.id == fact_id, ProfileFact.user_id == user_id)
    )
    return result.scalar_one_or_none()


async def list_facts(
    session: AsyncSession,
    *,
    profile_id: uuid.UUID,
    fact_type: str | None = None,
    status: str | None = None,
) -> list[ProfileFact]:
    statement = select(ProfileFact).where(ProfileFact.career_profile_id == profile_id)
    if fact_type is not None:
        statement = statement.where(ProfileFact.fact_type == fact_type)
    if status is not None:
        statement = statement.where(ProfileFact.status == status)
    statement = statement.order_by(ProfileFact.created_at)
    result = await session.execute(statement)
    return list(result.scalars().all())


async def list_facts_page(
    session: AsyncSession,
    *,
    profile_id: uuid.UUID,
    fact_type: str | None = None,
    status: str | None = None,
    after: tuple[datetime, uuid.UUID] | None = None,
    limit: int,
) -> list[ProfileFact]:
    """Keyset-страница фактов профиля (created_at, id ASC) — новые последними (S2.5a)."""
    statement = select(ProfileFact).where(ProfileFact.career_profile_id == profile_id)
    if fact_type is not None:
        statement = statement.where(ProfileFact.fact_type == fact_type)
    if status is not None:
        statement = statement.where(ProfileFact.status == status)
    if after is not None:
        statement = statement.where(tuple_(ProfileFact.created_at, ProfileFact.id) > after)
    statement = statement.order_by(ProfileFact.created_at, ProfileFact.id).limit(limit)
    result = await session.execute(statement)
    return list(result.scalars().all())


async def create_fact(session: AsyncSession, **fields: Any) -> ProfileFact:
    fact = ProfileFact(**fields)
    session.add(fact)
    await session.flush()
    return fact


async def update_fact(session: AsyncSession, fact: ProfileFact, **changes: Any) -> ProfileFact:
    """Правки подтверждения/редактирования; superseded-цепочку ведёт service (S2.4/2.5)."""
    for field_name, value in changes.items():
        setattr(fact, field_name, value)
    await session.flush()
    await session.refresh(fact)
    return fact


async def supersede_fact(
    session: AsyncSession, fact: ProfileFact, replacement_id: uuid.UUID
) -> ProfileFact:
    """Пометить факт superseded с указанием замены (STAGE_2_PLAN §4.7)."""
    fact.status = "superseded"
    fact.superseded_by = replacement_id
    await session.flush()
    await session.refresh(fact)
    return fact


async def count_draft_facts(session: AsyncSession, resume_id: uuid.UUID) -> int:
    result = await session.execute(
        select(func.count())
        .select_from(ProfileFact)
        .where(ProfileFact.resume_id == resume_id, ProfileFact.status == "draft")
    )
    return int(result.scalar_one())


async def count_profile_dependencies(
    session: AsyncSession, *, profile_id: uuid.UUID
) -> tuple[int, int]:
    """(резюме, факты) профиля — для guard'а удаления (D-7, S2.5b)."""
    resumes = await session.execute(
        select(func.count()).select_from(Resume).where(Resume.career_profile_id == profile_id)
    )
    facts = await session.execute(
        select(func.count())
        .select_from(ProfileFact)
        .where(ProfileFact.career_profile_id == profile_id)
    )
    return int(resumes.scalar_one()), int(facts.scalar_one())


async def list_resume_file_keys(session: AsyncSession, *, profile_id: uuid.UUID) -> list[str]:
    """file_key всех резюме профиля — S3-удаление после commit (D-7, F-5)."""
    result = await session.execute(
        select(Resume.file_key).where(Resume.career_profile_id == profile_id)
    )
    return [str(key) for key in result.scalars().all()]


async def supersede_drafts_of_resume(
    session: AsyncSession, *, resume_id: uuid.UUID
) -> list[ProfileFact]:
    """Все draft-факты резюме -> superseded (reparse, STAGE_2_PLAN §4.3); flush здесь."""
    result = await session.execute(
        select(ProfileFact).where(ProfileFact.resume_id == resume_id, ProfileFact.status == "draft")
    )
    rows = list(result.scalars().all())
    for row in rows:
        row.status = "superseded"
    if rows:
        await session.flush()
    return rows


# ---------- S2.3b: lifecycle API ----------


async def get_by_checksum(
    session: AsyncSession, *, user_id: uuid.UUID, checksum: str
) -> Resume | None:
    """Повторная загрузка того же файла → существующая запись (uq_resumes_user_checksum)."""
    result = await session.execute(
        select(Resume).where(Resume.user_id == user_id, Resume.checksum_sha256 == checksum)
    )
    return result.scalar_one_or_none()


async def set_status(
    session: AsyncSession,
    resume: Resume,
    status: str,
    *,
    parse_error: dict[str, Any] | None = None,
    parsed_at: datetime | None = None,
    language: str | None = None,
) -> Resume:
    """Переход статуса FSM (uploaded → parsing → parsed|failed) с сопутствующими полями."""
    resume.status = status
    resume.parse_error = parse_error
    if parsed_at is not None:
        resume.parsed_at = parsed_at
    if language is not None:
        resume.language = language
    await session.flush()
    await session.refresh(resume)
    return resume


async def list_resumes_page(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    limit: int,
    before: tuple[datetime, uuid.UUID] | None,
) -> list[Resume]:
    """Keyset-пагинация (created_at DESC, id DESC): строки строго «раньше» курсора."""
    statement = select(Resume).where(Resume.user_id == user_id)
    if before is not None:
        cursor_at, cursor_id = before
        statement = statement.where(
            or_(
                Resume.created_at < cursor_at,
                and_(Resume.created_at == cursor_at, Resume.id < cursor_id),
            )
        )
    statement = statement.order_by(Resume.created_at.desc(), Resume.id.desc()).limit(limit)
    result = await session.execute(statement)
    return list(result.scalars().all())


async def facts_summary(session: AsyncSession, resume_id: uuid.UUID) -> dict[tuple[str, str], int]:
    """Число фактов резюме по (status, fact_type) — для factsSummary в API."""
    result = await session.execute(
        select(ProfileFact.status, ProfileFact.fact_type, func.count())
        .where(ProfileFact.resume_id == resume_id)
        .group_by(ProfileFact.status, ProfileFact.fact_type)
    )
    return {(str(status), str(fact_type)): int(count) for status, fact_type, count in result.all()}


async def claim_reparse(
    session: AsyncSession, *, user_id: uuid.UUID, resume_id: uuid.UUID
) -> Resume | None:
    """Атомарный claim reparse: parsed|failed → parsing; None — идёт другой parse (409)."""
    result = await session.execute(
        update(Resume)
        .where(
            Resume.id == resume_id,
            Resume.user_id == user_id,
            Resume.status.in_(["parsed", "failed"]),
        )
        .values(status="parsing", parse_error=None)
    )
    if int(getattr(result, "rowcount", 0) or 0) == 0:
        return None
    resume = await get_by_id(session, user_id=user_id, resume_id=resume_id)
    if resume is None:
        return None
    await session.refresh(resume)
    return resume
