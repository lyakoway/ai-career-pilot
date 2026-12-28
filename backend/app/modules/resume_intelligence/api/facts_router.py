"""Роутер фактов (S2.5a): list / ручное добавление / confirm-edit-reject.

Tenant-изоляция: чужой профиль/факт → 404 (не раскрываем существование).
Транзакция — get_session (commit на успех), background-задач нет.
"""

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Path, Query

from app.modules.identity.api.deps import CurrentUser, DbSession
from app.modules.resume_intelligence import facts_service
from app.modules.resume_intelligence.api.fact_schemas import (
    FactCreateRequest,
    FactListResponse,
    FactPatchRequest,
    FactResponse,
)

router = APIRouter(prefix="/api/v1", tags=["facts"])

ProfileId = Annotated[uuid.UUID, Path()]
FactId = Annotated[uuid.UUID, Path()]
FactLimit = Annotated[int, Query(ge=1, le=100)]
TypeFilter = Annotated[Literal["skill", "experience", "project", "education"] | None, Query()]
StatusFilter = Annotated[Literal["draft", "confirmed", "rejected", "superseded"] | None, Query()]


@router.get(
    "/career-profiles/{profile_id}/facts",
    response_model=FactListResponse,
)
async def list_facts(
    profile_id: ProfileId,
    session: DbSession,
    user: CurrentUser,
    type: TypeFilter = None,
    status: StatusFilter = None,
    limit: FactLimit = 50,
    cursor: str | None = None,
) -> FactListResponse:
    """Факты профиля владельца: фильтры type/status, keyset ASC (новые последними)."""
    rows, next_cursor = await facts_service.list_facts(
        session,
        user_id=user.id,
        profile_id=profile_id,
        fact_type=type,
        status=status,
        limit=limit,
        cursor=cursor,
    )
    return FactListResponse.model_validate(
        {
            "items": [FactResponse.from_fact(row).model_dump(by_alias=True) for row in rows],
            "nextCursor": next_cursor,
        }
    )


@router.post(
    "/career-profiles/{profile_id}/facts",
    response_model=FactResponse,
    status_code=201,
)
async def add_manual_fact(
    profile_id: ProfileId,
    request: FactCreateRequest,
    session: DbSession,
    user: CurrentUser,
) -> FactResponse:
    """Ручной факт: source=user_input, сразу confirmed (человек внёс сам)."""
    fact = await facts_service.add_manual_fact(
        session,
        user_id=user.id,
        profile_id=profile_id,
        fact_type=request.fact_type,
        payload_api=request.payload,
    )
    return FactResponse.from_fact(fact)


@router.patch("/facts/{fact_id}", response_model=FactResponse)
async def apply_fact_action(
    fact_id: FactId,
    request: FactPatchRequest,
    session: DbSession,
    user: CurrentUser,
) -> FactResponse:
    """confirm/edit/reject с оптимистичной блокировкой expectedUpdatedAt."""
    fact = await facts_service.apply_fact_action(
        session,
        user_id=user.id,
        fact_id=fact_id,
        action=request.action,
        expected_updated_at=request.expected_updated_at,
        payload_edits=request.payload_edits,
    )
    return FactResponse.from_fact(fact)
