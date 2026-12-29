"""Роутер career-profiles (S2.5b): CRUD, hard filters, activate, guarded delete (D-7).

Tenant-изоляция: чужой id → 404 на каждом эндпоинте. DELETE каскадом удаляет
резюме с файлами и факты — требует confirm=true; S3-префиксы удаляет
background-задача ПОСЛЕ явного commit в service (F-5).
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Path, Query

from app.modules.career_profile import service
from app.modules.career_profile.api.deps import CurrentUser, DbSession, StorageDep
from app.modules.career_profile.api.schemas import (
    CareerProfileCreate,
    CareerProfileListResponse,
    CareerProfilePatch,
    CareerProfileResponse,
)

router = APIRouter(prefix="/api/v1", tags=["career-profiles"])

ProfileId = Annotated[uuid.UUID, Path()]


@router.get("/career-profiles", response_model=CareerProfileListResponse)
async def list_profiles(session: DbSession, user: CurrentUser) -> CareerProfileListResponse:
    """Все профили владельца (createdAt ASC); объём мал — nextCursor всегда null."""
    profiles = await service.list_profiles(session, user_id=user.id)
    return CareerProfileListResponse.model_validate(
        {
            "items": [
                CareerProfileResponse.from_profile(profile).model_dump(by_alias=True)
                for profile in profiles
            ],
            "nextCursor": None,
        }
    )


@router.post("/career-profiles", response_model=CareerProfileResponse, status_code=201)
async def create_profile(
    request: CareerProfileCreate, session: DbSession, user: CurrentUser
) -> CareerProfileResponse:
    """Создать профиль охоты (hard filters валидируются, DATABASE §3.2.1)."""
    profile = await service.create_profile(session, user_id=user.id, data=request)
    return CareerProfileResponse.from_profile(profile)


@router.get("/career-profiles/{profile_id}", response_model=CareerProfileResponse)
async def get_profile(
    profile_id: ProfileId, session: DbSession, user: CurrentUser
) -> CareerProfileResponse:
    """Профиль владельца; чужой id → 404."""
    profile = await service.get_profile(session, user_id=user.id, profile_id=profile_id)
    return CareerProfileResponse.from_profile(profile)


@router.patch("/career-profiles/{profile_id}", response_model=CareerProfileResponse)
async def update_profile(
    profile_id: ProfileId,
    request: CareerProfilePatch,
    session: DbSession,
    user: CurrentUser,
) -> CareerProfileResponse:
    """PATCH: только переданные поля; version +1 при реальном изменении.
    isActive патчить нельзя — только эндпоинт activate.
    """
    profile = await service.update_profile(
        session, user_id=user.id, profile_id=profile_id, data=request
    )
    return CareerProfileResponse.from_profile(profile)


@router.delete("/career-profiles/{profile_id}", status_code=204)
async def delete_profile(
    profile_id: ProfileId,
    background_tasks: BackgroundTasks,
    session: DbSession,
    user: CurrentUser,
    storage: StorageDep,
    confirm: Annotated[bool, Query()] = False,
) -> None:
    """Удаление профиля (D-7): без confirm=true → 422 с количествами потерь."""
    file_keys = await service.delete_profile(
        session, user_id=user.id, profile_id=profile_id, confirm=confirm
    )
    for file_key in file_keys:
        prefix = file_key.rsplit("/", 1)[0] + "/"
        background_tasks.add_task(storage.delete_prefix, prefix)


@router.post("/career-profiles/{profile_id}/activate", response_model=CareerProfileResponse)
async def activate_profile(
    profile_id: ProfileId, session: DbSession, user: CurrentUser
) -> CareerProfileResponse:
    """Активировать профиль (атомарный переключатель — один активный на пользователя)."""
    profile = await service.activate_profile(session, user_id=user.id, profile_id=profile_id)
    return CareerProfileResponse.from_profile(profile)
