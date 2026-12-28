"""Публичный сервисный API career_profile (вызывается другими модулями, ARCHITECTURE §4.2).

Возвращает только идентификаторы (ORM-модели модуль не покидают). Вызывается в
транзакции вызывающего — общий commit.
"""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.career_profile import repository

__all__ = ["bump_version", "ensure_default_profile_id", "get_owned_profile_id"]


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
