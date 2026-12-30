"""Фоновый пайплайн резюме (STAGE_2_PLAN §4.3): parse в subprocess → extraction → статусы.

Правила:
- запускается как background-задача ПОСЛЕ явного commit'а запроса (F-5 в docs/plan);
- НИКОГДА не бросает исключений: любая ошибка → resume.failed + audit resume.failed;
- транзакции короткие, разбор файла и LLM — вне транзакций; текст резюме не логируется;
- watchdog при старте приложения: застрявшие uploaded/parsing → failed (S2.4b, §14).
"""

import asyncio
import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import structlog
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.storage import Storage
from app.core.storage_errors import StorageError
from app.llm.client import LLMClient
from app.llm.invocations import record_invocation
from app.llm.prompt_loader import EXTRACTION_PROMPT_NAME
from app.llm.tracing import Tracer
from app.modules.identity.api.audit import append_audit
from app.modules.resume_intelligence import repository
from app.modules.resume_intelligence.analyzer.persist import apply_extraction
from app.modules.resume_intelligence.analyzer.pipeline import extract_facts
from app.modules.resume_intelligence.models import Resume
from app.modules.resume_intelligence.parser.errors import ParseFailure
from app.modules.resume_intelligence.parser.runner import parse_resume_bytes

__all__ = ["PipelineDeps", "mark_interrupted_resumes_failed", "run_resume_pipeline"]

_LOGGER = structlog.get_logger("resume.pipeline")
# Глобальный предел параллельных parse (STAGE_2_PLAN §2.1 п.10)
_SLOTS = asyncio.Semaphore(2)
_STORAGE_ERROR_MESSAGE = "Resume file is unavailable in storage"
_EXTRACTION_ERROR_STATUS = "error:external_service_error"


@dataclass(frozen=True)
class PipelineDeps:
    session_factory: async_sessionmaker[AsyncSession]
    storage: Storage
    settings: Settings
    llm: LLMClient
    tracer: Tracer | None = None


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
    trace_id: str | None = None
    trace_status = "failed"
    trace_context: dict[str, Any] = {"resume_id": str(resume_id)}
    if deps.tracer is not None:
        trace_id = await deps.tracer.start_trace(
            name="resume.parse",
            session_id=f"resume-{resume_id}",
            metadata={"resume_id": str(resume_id)},
        )
    try:
        async with deps.session_factory() as session:
            resume = await repository.get_by_id(session, user_id=user_id, resume_id=resume_id)
            if resume is None or resume.status != "parsing":
                _LOGGER.warning(
                    "resume_pipeline_precondition_failed",
                    resume_id=str(resume_id),
                    status=None if resume is None else resume.status,
                )
                trace_status = "skipped"
                return
            file_key = resume.file_key

        try:
            data = await deps.storage.get_object(file_key)
            result = await parse_resume_bytes(data)
        except ParseFailure as exc:
            trace_status = "failed"
            trace_context["code"] = exc.code
            await _mark_failed(
                deps, resume_id=resume_id, user_id=user_id, code=exc.code, message=exc.message
            )
            return
        except StorageError:
            _LOGGER.warning("resume_pipeline_storage_error", resume_id=str(resume_id))
            trace_status = "failed"
            trace_context["code"] = "storage_error"
            await _mark_failed(
                deps,
                resume_id=resume_id,
                user_id=user_id,
                code="storage_error",
                message=_STORAGE_ERROR_MESSAGE,
            )
            return

        extracted = await extract_facts(
            deps.llm,
            sections=[(section.name, section.text) for section in result.sections],
            resume_id=resume_id,
            trace_id=trace_id,
        )

        try:
            async with deps.session_factory() as session:
                resume = await repository.get_by_id(session, user_id=user_id, resume_id=resume_id)
                if resume is None or resume.status != "parsing":
                    trace_status = "skipped"
                    return
                if extracted.llm_error is not None:
                    # Строка ai_invocations со следом ошибки (F-11) + failed в той же транзакции.
                    error = extracted.llm_error
                    await record_invocation(
                        session,
                        user_id=user_id,
                        purpose="resume_parse",
                        provider=error.last_provider or "unknown",
                        model=error.last_model or "unknown",
                        prompt_version=EXTRACTION_PROMPT_NAME,
                        tokens_in=0,
                        tokens_out=0,
                        cost_usd=Decimal("0"),
                        latency_ms=sum(attempt.latency_ms for attempt in error.attempts),
                        status=_EXTRACTION_ERROR_STATUS,
                    )
                    await repository.set_status(
                        session,
                        resume,
                        "failed",
                        parse_error={
                            "code": "extraction_failed",
                            "message": "Fact extraction failed",
                            "retried": False,
                        },
                    )
                    await append_audit(
                        session,
                        user_id=user_id,
                        action="resume.failed",
                        resource_type="resume",
                        resource_id=resume_id,
                        context={"code": "extraction_failed"},
                    )
                    await session.commit()
                    trace_status = "failed"
                    trace_context["code"] = "extraction_failed"
                    _LOGGER.warning(
                        "resume_extraction_failed",
                        resume_id=str(resume_id),
                        attempts=len(error.attempts),
                    )
                    return
                stats = await apply_extraction(
                    session, resume=resume, result=extracted, language=result.language
                )
                await session.commit()
        except Exception as exc:  # БД недоступна — переводим в failed отдельной транзакцией
            _LOGGER.error(
                "resume_pipeline_commit_error",
                resume_id=str(resume_id),
                error=type(exc).__name__,
                exc_info=True,
            )
            trace_status = "failed"
            trace_context["code"] = "internal_error"
            await _mark_failed(
                deps,
                resume_id=resume_id,
                user_id=user_id,
                code="internal_error",
                message="Parsing failed",
            )
            return
        trace_status = "parsed"
        trace_context.update({"drafts": stats.drafts_created, "rejected": stats.rejected})
        _LOGGER.info(
            "resume_parsed",
            resume_id=str(resume_id),
            language=result.language,
            pages=result.pages,
            drafts=stats.drafts_created,
            rejected=stats.rejected,
        )
    finally:
        if deps.tracer is not None and trace_id is not None:
            await deps.tracer.end_trace(
                trace_id=trace_id, metadata={**trace_context, "status": trace_status}
            )


async def mark_interrupted_resumes_failed(session_factory: async_sessionmaker[AsyncSession]) -> int:
    """Watchdog при старте (STAGE_2_PLAN §14): застрявшие uploaded/parsing → failed.

    Приложение могло умереть в середине parse: статус без финала получил бы 409 на
    reparse навсегда. Возвращает число переведённых резюме (для лога старта).
    """
    async with session_factory() as session:
        result = await session.execute(
            update(Resume)
            .where(Resume.status.in_(("uploaded", "parsing")))
            .values(
                status="failed",
                parse_error={
                    "code": "interrupted",
                    "message": "Parsing was interrupted by application restart",
                    "retried": False,
                },
            )
        )
        await session.commit()
        # rowcount есть только у CursorResult; типизация Result его не объявляет
        return int(getattr(result, "rowcount", 0) or 0)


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
