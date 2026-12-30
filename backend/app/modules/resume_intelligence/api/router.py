"""Роутер resume_intelligence: /api/v1/resumes (STAGE_2_PLAN §6 «S2.3», API_SPEC §2.4).

Background-задачи планируются ТОЛЬКО после явного commit'а в service
(teardown get_session в FastAPI 0.162 выполняется позже background-задач — F-5).
"""

import uuid
from typing import Annotated

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Path,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.storage import Storage
from app.llm.client import LLMClient
from app.modules.resume_intelligence import pipeline, service
from app.modules.resume_intelligence.api.deps import (
    AppSettings,
    CurrentUser,
    DbSession,
    StorageDep,
    assert_upload_content_length,
)
from app.modules.resume_intelligence.api.schemas import (
    FactsSummary,
    ResumeDetail,
    ResumeFileResponse,
    ResumeListResponse,
    ResumeResponse,
)
from app.modules.resume_intelligence.files import read_upload_with_cap

router = APIRouter(prefix="/api/v1", tags=["resumes"])

ResumeId = Annotated[uuid.UUID, Path()]
PageLimit = Annotated[int, Query(ge=1, le=100)]


def _request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


def _pipeline_deps(request: Request, storage: Storage) -> pipeline.PipelineDeps:
    session_factory: async_sessionmaker[AsyncSession] = request.app.state.session_factory
    settings: Settings = request.app.state.settings
    llm: LLMClient = request.app.state.llm_client
    tracer = request.app.state.tracer
    return pipeline.PipelineDeps(
        session_factory=session_factory, storage=storage, settings=settings, llm=llm, tracer=tracer
    )


def _schedule_parse(
    background_tasks: BackgroundTasks,
    request: Request,
    storage: Storage,
    resume_id: uuid.UUID,
    user_id: uuid.UUID,
) -> None:
    background_tasks.add_task(
        pipeline.run_resume_pipeline,
        _pipeline_deps(request, storage),
        resume_id=resume_id,
        user_id=user_id,
    )


@router.post("/resumes", response_model=ResumeResponse, status_code=status.HTTP_202_ACCEPTED)
async def upload_resume(
    _content_length: Annotated[None, Depends(assert_upload_content_length)],
    request: Request,
    response: Response,
    background_tasks: BackgroundTasks,
    session: DbSession,
    user: CurrentUser,
    storage: StorageDep,
    resume_file: Annotated[UploadFile, File(alias="resume")],
) -> ResumeResponse:
    """Загрузка PDF/DOCX (≤ 15 МБ): 202 — запущен parse; 200 — файл уже загружен (checksum)."""
    data = await read_upload_with_cap(resume_file)
    try:
        stored, created = await service.upload_resume(
            session,
            storage,
            user_id=user.id,
            data=data,
            declared_mime=resume_file.content_type,
            filename=resume_file.filename,
            request_id=_request_id(request),
        )
    finally:
        await resume_file.close()
    if created:
        # commit уже выполнен в service — задача видит строку резюме
        _schedule_parse(background_tasks, request, storage, stored.id, user.id)
    else:
        response.status_code = status.HTTP_200_OK
    return ResumeResponse.from_resume(stored)


@router.get("/resumes", response_model=ResumeListResponse)
async def list_resumes(
    session: DbSession, user: CurrentUser, limit: PageLimit = 50, cursor: str | None = None
) -> ResumeListResponse:
    """Список резюме владельца: keyset-пагинация (limit ≤ 100), новые первыми."""
    rows, next_cursor = await service.list_resumes(
        session, user_id=user.id, limit=limit, cursor=cursor
    )
    return ResumeListResponse.model_validate(
        {
            "items": [ResumeResponse.from_resume(row).model_dump(by_alias=True) for row in rows],
            "nextCursor": next_cursor,
        }
    )


@router.get("/resumes/{resume_id}", response_model=ResumeDetail)
async def get_resume(resume_id: ResumeId, session: DbSession, user: CurrentUser) -> ResumeDetail:
    """Статус/метаданные + factsSummary. Чужой id → 404."""
    resume = await service.get_resume(session, user_id=user.id, resume_id=resume_id)
    summary = await service.build_facts_summary(session, resume_id=resume.id)
    return ResumeDetail.model_validate(
        {
            **ResumeResponse.from_resume(resume).model_dump(by_alias=True),
            "factsSummary": FactsSummary.model_validate(summary).model_dump(by_alias=True),
        }
    )


@router.get("/resumes/{resume_id}/file", response_model=ResumeFileResponse)
async def get_resume_file(
    resume_id: ResumeId,
    session: DbSession,
    user: CurrentUser,
    storage: StorageDep,
    settings: AppSettings,
) -> ResumeFileResponse:
    """Presigned URL (TTL ≤ 900) — только владельцу, после проверки владения."""
    url, ttl, resume = await service.get_resume_file(
        session, storage, settings, user_id=user.id, resume_id=resume_id
    )
    return ResumeFileResponse.model_validate(
        {
            "downloadUrl": url,
            "expiresIn": ttl,
            "filename": resume.filename or "resume",
            "contentType": resume.mime_type or "application/octet-stream",
        }
    )


@router.delete("/resumes/{resume_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_resume(
    resume_id: ResumeId,
    request: Request,
    background_tasks: BackgroundTasks,
    session: DbSession,
    user: CurrentUser,
    storage: StorageDep,
) -> Response:
    """Удаление: confirmed-факты переживают, draft — каскад; S3-объект — после commit."""
    file_key = await service.delete_resume(
        session, user_id=user.id, resume_id=resume_id, request_id=_request_id(request)
    )
    # commit уже выполнен в service — объект удаляем после фиксации удаления в БД
    background_tasks.add_task(service.delete_object_best_effort, storage, file_key)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/resumes/{resume_id}/reparse",
    response_model=ResumeResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def reparse_resume(
    resume_id: ResumeId,
    request: Request,
    background_tasks: BackgroundTasks,
    session: DbSession,
    user: CurrentUser,
    storage: StorageDep,
) -> ResumeResponse:
    """Повторный parse: 202; 409 если parse уже идёт (uploaded/parsing)."""
    resume = await service.request_reparse(
        session, user_id=user.id, resume_id=resume_id, request_id=_request_id(request)
    )
    _schedule_parse(background_tasks, request, storage, resume.id, user.id)
    return ResumeResponse.from_resume(resume)
