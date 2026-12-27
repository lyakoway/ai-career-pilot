"""Фоновый пайплайн резюме (STAGE_2_PLAN §4.3): parse в subprocess → статус + аудит.

Правила:
- запускается как background-задача ПОСЛЕ явного commit'а запроса (F-5 в docs/plan);
- НИКОГДА не бросает исключений: любая ошибка → resume.failed + audit resume.failed;
- транзакции короткие, разбор файла — вне транзакций; текст резюме не логируется (PII).
"""

import asyncio
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.storage import Storage
from app.core.storage_errors import StorageError
from app.modules.identity.api.audit import append_audit
from app.modules.resume_intelligence import repository
from app.modules.resume_intelligence.parser.errors import ParseFailure
from app.modules.resume_intelligence.parser.runner import parse_resume_bytes

__all__ = ["PipelineDeps", "run_resume_pipeline"]

_LOGGER = structlog.get_logger("resume.pipeline")
# Глобальный предел параллельных parse (STAGE_2_PLAN §2.1 п.10)
_SLOTS = asyncio.Semaphore(2)
_STORAGE_ERROR_MESSAGE = "Resume file is unavailable in storage"


@dataclass(frozen=True)
class PipelineDeps:
    session_factory: async_sessionmaker[AsyncSession]
    storage: Storage
    settings: Settings


async def run_resume_pipeline(
    deps: PipelineDeps, *, resume_id: uuid.UUID, user_id: uuid.UUID
) -> None:
    """Фоновая задача: parsing → parsed|failed. Исключений наружу не бросает."""
    try:
        async with _SLOTS:
            await _run(deps, resume_id=resume_id, user_id=user_id)
    except Exception as exc:  # страховка: статус всегда получает финальное значение
        _LOGGER.error(
            "resume_pipeline_unexpected_error",
            resume_id=str(resume_id),
            error=type(exc).__name__,
            exc_info=True,
        )
        await _mark_failed(
            deps,
            resume_id=resume_id,
            user_id=user_id,
            code="internal_error",
            message="Parsing failed",
        )


async def _run(deps: PipelineDeps, *, resume_id: uuid.UUID, user_id: uuid.UUID) -> None:
    async with deps.session_factory() as session:
        resume = await repository.get_by_id(session, user_id=user_id, resume_id=resume_id)
        if resume is None or resume.status != "parsing":
            _LOGGER.warning(
                "resume_pipeline_precondition_failed",
                resume_id=str(resume_id),
                status=None if resume is None else resume.status,
            )
            return
        file_key = resume.file_key

    try:
        data = await deps.storage.get_object(file_key)
        result = await parse_resume_bytes(data)
    except ParseFailure as exc:
        await _mark_failed(
            deps, resume_id=resume_id, user_id=user_id, code=exc.code, message=exc.message
        )
        return
    except StorageError:
        _LOGGER.warning("resume_pipeline_storage_error", resume_id=str(resume_id))
        await _mark_failed(
            deps,
            resume_id=resume_id,
            user_id=user_id,
            code="storage_error",
            message=_STORAGE_ERROR_MESSAGE,
        )
        return

    try:
        async with deps.session_factory() as session:
            resume = await repository.get_by_id(session, user_id=user_id, resume_id=resume_id)
            if resume is None or resume.status != "parsing":
                return
            await repository.set_status(
                session,
                resume,
                "parsed",
                parsed_at=datetime.now(UTC),
                language=result.language,
            )
            await append_audit(
                session,
                user_id=user_id,
                action="resume.parsed",
                resource_type="resume",
                resource_id=resume_id,
                context={"pages": result.pages, "sections": len(result.sections)},
            )
            await session.commit()
    except Exception as exc:  # БД недоступна — переводим в failed отдельной транзакцией
        _LOGGER.error(
            "resume_pipeline_commit_error",
            resume_id=str(resume_id),
            error=type(exc).__name__,
            exc_info=True,
        )
        await _mark_failed(
            deps,
            resume_id=resume_id,
            user_id=user_id,
            code="internal_error",
            message="Parsing failed",
        )
        return
    _LOGGER.info(
        "resume_parsed", resume_id=str(resume_id), language=result.language, pages=result.pages
    )


async def _mark_failed(
    deps: PipelineDeps, *, resume_id: uuid.UUID, user_id: uuid.UUID, code: str, message: str
) -> None:
    """Отдельная короткая транзакция; собственные ошибки только логируем."""
    try:
        async with deps.session_factory() as session:
            resume = await repository.get_by_id(session, user_id=user_id, resume_id=resume_id)
            if resume is None or resume.status != "parsing":
                return
            await repository.set_status(
                session,
                resume,
                "failed",
                parse_error={"code": code, "message": message, "retried": False},
            )
            await append_audit(
                session,
                user_id=user_id,
                action="resume.failed",
                resource_type="resume",
                resource_id=resume_id,
                context={"code": code},
            )
            await session.commit()
    except Exception as exc:  # статус останется parsing — его закроет watchdog при старте (S2.4b)
        _LOGGER.error(
            "resume_pipeline_mark_failed_error",
            resume_id=str(resume_id),
            error=type(exc).__name__,
            exc_info=True,
        )
