"""Публичный сервисный API career_profile (вызывается другими модулями, ARCHITECTURE §4.2).

Функции CRUD работают с ORM-моделью, но покидают модуль только внутри собственного
роутера (api/router.py). Вызовы чужих модулей (факты/резюме) — только через публичный
API того модуля (resume_intelligence.service). Вызывается в транзакции вызывающего —
общий commit; исключением delete_profile (явный commit до S3-удаления, F-5).
"""

import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFoundError, ValidationError
from app.modules.career_profile import repository
from app.modules.career_profile.schemas import validate_hard_filters

if TYPE_CHECKING:
    from app.modules.career_profile.models import CareerProfile
    from app.modules.career_profile.schemas import CareerProfileCreateIn, CareerProfilePatchIn

__all__ = [
    "bump_version",
    "create_profile",
    "delete_profile",
    "ensure_default_profile_id",
    "get_owned_profile_id",
    "get_profile",
    "list_profiles",
    "update_profile",
]


def _model_dump_list(items: Any) -> list[dict[str, Any]]:
    """Список pydantic-моделей -> список plain-dict (для JSONB-колонок)."""
    return [item.model_dump(by_alias=False) for item in items]


async def ensure_default_profile_id(session: AsyncSession, *, user_id: uuid.UUID) -> uuid.UUID:
    """Профиль, в который попадают факты загруженного резюме (STAGE_2_PLAN Q-1).

    Первый профиль пользователя; если профилей нет — создаётся «Default»
    (is_active=false до явной activate).
    """
    profile = await repository.ensure_default(session, user_id)
    return profile.id


async def get_owned_profile_id(
    session: AsyncSession, *, user_id: uuid.UUID, profile_id: uuid.UUID
) -> uuid.UUID | None:
    """id профиля владельца; чужой/несуществующий id → None (tenant-изоляция, 404)."""
    profile = await repository.get_by_id(session, user_id=user_id, profile_id=profile_id)
    return profile.id if profile is not None else None


async def bump_version(session: AsyncSession, *, profile_id: uuid.UUID) -> None:
    """Инкремент version профиля (изменения набора confirmed-фактов, S2.5a)."""
    await repository.bump_version(session, profile_id=profile_id)


async def _audit(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    action: str,
    profile_id: uuid.UUID,
    context_extra: dict[str, Any] | None = None,
) -> None:
    """Аудит career_profile.* через публичный фасад identity.api.audit (K-6).

    Контекст — только id/счётчики (SECURITY §11: без PII).
    """
    from app.modules.identity.api.audit import append_audit

    context: dict[str, Any] = {"profileId": str(profile_id), **(context_extra or {})}
    await append_audit(
        session,
        user_id=user_id,
        action=action,
        resource_type="career_profile",
        resource_id=profile_id,
        context=context,
    )


async def create_profile(
    session: AsyncSession, *, user_id: uuid.UUID, data: "CareerProfileCreateIn"
) -> "CareerProfile":
    """Создать профиль охоты (hard filters валидируются, DATABASE §3.2.1)."""
    hard_filters = validate_hard_filters(data.hard_filters)
    profile = await repository.create(
        session,
        user_id=user_id,
        name=data.name,
        target_roles=_model_dump_list(data.target_roles),
        salary_min=data.salary_min,
        salary_max=data.salary_max,
        currency=data.currency,
        locations=_model_dump_list(data.locations),
        work_formats=list(data.work_formats),
        employment_types=list(data.employment_types),
        relocation=data.relocation.model_dump(),
        languages=_model_dump_list(data.languages),
        hard_filters=hard_filters,
        settings=data.settings,
    )
    await _audit(session, user_id=user_id, action="career_profile.created", profile_id=profile.id)
    return profile


async def get_profile(
    session: AsyncSession, *, user_id: uuid.UUID, profile_id: uuid.UUID
) -> "CareerProfile":
    """Профиль владельца; чужой id → NotFoundError (404, не раскрываем существование)."""
    profile = await repository.get_by_id(session, user_id=user_id, profile_id=profile_id)
    if profile is None:
        raise NotFoundError
    return profile


async def list_profiles(session: AsyncSession, *, user_id: uuid.UUID) -> list["CareerProfile"]:
    """Все профили владельца (createdAt ASC); nextCursor всегда null (объём мал)."""
    return await repository.list_by_user(session, user_id)


def _profile_changes(data: "CareerProfilePatchIn") -> dict[str, Any]:
    """Явно переданные поля -> dict для БД; hard_filters валидируются."""
    changes: dict[str, Any] = {}
    for field_name in (
        "name",
        "salary_min",
        "salary_max",
        "currency",
        "work_formats",
        "employment_types",
        "settings",
    ):
        value = getattr(data, field_name)
        if value is not None:
            changes[field_name] = value
    if data.target_roles is not None:
        changes["target_roles"] = _model_dump_list(data.target_roles)
    if data.locations is not None:
        changes["locations"] = _model_dump_list(data.locations)
    if data.relocation is not None:
        changes["relocation"] = data.relocation.model_dump()
    if data.languages is not None:
        changes["languages"] = _model_dump_list(data.languages)
    if data.hard_filters is not None:
        changes["hard_filters"] = validate_hard_filters(data.hard_filters)
    return changes


async def update_profile(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    profile_id: uuid.UUID,
    data: "CareerProfilePatchIn",
) -> "CareerProfile":
    """PATCH: только переданные поля; version +1 лишь при реальном изменении значений."""
    profile = await repository.get_by_id(session, user_id=user_id, profile_id=profile_id)
    if profile is None:
        raise NotFoundError
    changes = _profile_changes(data)
    changed = any(getattr(profile, field_name) != value for field_name, value in changes.items())
    if not changed:
        return profile
    updated = await repository.update_fields(session, profile, **changes)
    await _audit(session, user_id=user_id, action="career_profile.updated", profile_id=profile_id)
    return updated


async def activate_profile(
    session: AsyncSession, *, user_id: uuid.UUID, profile_id: uuid.UUID
) -> "CareerProfile":
    """Активировать (деактивировав прочие — partial unique); чужой id → 404."""
    await get_profile(session, user_id=user_id, profile_id=profile_id)
    await repository.activate(session, user_id=user_id, profile_id=profile_id)
    profile = await repository.get_by_id(session, user_id=user_id, profile_id=profile_id)
    assert profile is not None  # только что проверен
    await _audit(session, user_id=user_id, action="career_profile.activated", profile_id=profile_id)
    return profile


async def delete_profile(
    session: AsyncSession, *, user_id: uuid.UUID, profile_id: uuid.UUID, confirm: bool
) -> list[str]:
    """Удаление профиля (D-7): без confirm → 422 с количествами; с confirm → 204-путь.

    Каскад схемы удаляет факты и резюме; file_key собираются ДО удаления, commit
    выполняется здесь ЯВНО — S3-префиксы удаляет background-задача после фиксации (F-5).
    Возвращает список file_key удалённых резюме.
    """
    profile = await repository.get_by_id(session, user_id=user_id, profile_id=profile_id)
    if profile is None:
        raise NotFoundError
    from app.modules.resume_intelligence import service as resume_intelligence_service

    counts = await resume_intelligence_service.count_profile_dependencies(
        session, profile_id=profile.id
    )
    if not confirm:
        raise ValidationError(
            code="domain_rule_violation",
            details={
                "confirmRequired": True,
                "resumes": counts["resumes"],
                "facts": counts["facts"],
            },
        )
    file_keys = await resume_intelligence_service.list_resume_file_keys(
        session, profile_id=profile.id
    )
    await repository.delete(session, profile)
    await _audit(
        session,
        user_id=user_id,
        action="career_profile.deleted",
        profile_id=profile_id,
        context_extra={"resumes": counts["resumes"], "facts": counts["facts"]},
    )
    await session.commit()  # явный commit: S3-удаление — после фиксации (F-5)
    return file_keys
