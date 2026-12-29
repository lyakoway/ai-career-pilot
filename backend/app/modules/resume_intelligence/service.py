"""Сценарии resume_intelligence (STAGE_2_PLAN §4.3, §11).

Транзакционная граница: upload / delete / reparse коммитят ЯВНО до планирования
background-задачи — в FastAPI 0.162 teardown зависимостей с yield (commit в
get_session) выполняется ПОСЛЕ background-задач (F-5, docs/plan/README.md).
"""

import base64
import binascii
import contextlib
import json
import uuid
from datetime import datetime
from typing import Any

import structlog
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from uuid6 import uuid7

from app.core.config import Settings
from app.core.errors import ConflictError, NotFoundError, ValidationError
from app.core.storage import Storage
from app.core.storage_errors import StorageError
from app.modules.career_profile import service as profile_service
from app.modules.identity.api.audit import append_audit
from app.modules.resume_intelligence import files, repository
from app.modules.resume_intelligence.models import Resume

__all__ = [
    "build_facts_summary",
    "count_profile_dependencies",
    "decode_cursor",
    "delete_object_best_effort",
    "delete_resume",
    "encode_cursor",
    "get_resume",
    "get_resume_file",
    "list_resume_file_keys",
    "list_resumes",
    "request_reparse",
    "upload_resume",
]

_LOGGER = structlog.get_logger("resume.service")
_PRESIGN_TTL_CAP_SECONDS = 900


async def upload_resume(
    session: AsyncSession,
    storage: Storage,
    *,
    user_id: uuid.UUID,
    data: bytes,
    declared_mime: str | None,
    filename: str | None,
    request_id: str | None,
) -> tuple[Resume, bool]:
    """Валидация → S3 put → INSERT (uploaded→parsing) + audit → ЯВНЫЙ commit.

    Возвращает (resume, created). Повтор того же файла (checksum) → (existing, False).
    """
    upload = files.validate_upload(data, declared_mime=declared_mime, filename=filename)
    existing = await repository.get_by_checksum(session, user_id=user_id, checksum=upload.checksum)
    if existing is not None:
        return existing, False

    profile_id = await profile_service.ensure_default_profile_id(session, user_id=user_id)
    resume_id = uuid7()
    # Ключ генерирует сервер: users/{uid}/resumes/{id}/{sanitized} (SECURITY §4)
    file_key = f"users/{user_id}/resumes/{resume_id}/{upload.filename}"
    await storage.put_object(file_key, data, upload.mime_type)
    try:
        resume = await repository.create_resume(
            session,
            id=resume_id,
            user_id=user_id,
            career_profile_id=profile_id,
            file_key=file_key,
            filename=upload.filename,
            mime_type=upload.mime_type,
            size_bytes=len(data),
            checksum_sha256=upload.checksum,
            status="uploaded",
        )
        await repository.set_status(session, resume, "parsing")
        await append_audit(
            session,
            user_id=user_id,
            action="resume.uploaded",
            resource_type="resume",
            resource_id=resume_id,
            request_id=request_id,
            context={"sizeBytes": len(data), "mimeType": upload.mime_type},
        )
        await session.commit()
    except IntegrityError:
        # Конкурентная загрузка того же файла: победитель уже закоммитил (uq user+checksum)
        await session.rollback()
        with contextlib.suppress(StorageError):
            await storage.delete_object(file_key)
        existing = await repository.get_by_checksum(
            session, user_id=user_id, checksum=upload.checksum
        )
        if existing is None:
            raise
        return existing, False
    except Exception:
        # S3-объект без записи в БД не должен оставаться («сирота»)
        with contextlib.suppress(StorageError):
            await storage.delete_object(file_key)
        raise
    return resume, True


async def get_resume(session: AsyncSession, *, user_id: uuid.UUID, resume_id: uuid.UUID) -> Resume:
    """Резюме владельца; чужой id → NotFoundError (404, не раскрываем существование)."""
    resume = await repository.get_by_id(session, user_id=user_id, resume_id=resume_id)
    if resume is None:
        raise NotFoundError
    return resume


async def count_profile_dependencies(
    session: AsyncSession, *, profile_id: uuid.UUID
) -> dict[str, int]:
    """(резюме, факты) профиля — публичный API для guard'а удаления профиля (S2.5b, D-7)."""
    resumes, facts = await repository.count_profile_dependencies(session, profile_id=profile_id)
    return {"resumes": resumes, "facts": facts}


async def list_resume_file_keys(session: AsyncSession, *, profile_id: uuid.UUID) -> list[str]:
    """file_key всех резюме профиля — публичный API для удаления объектов (S2.5b, D-7)."""
    return await repository.list_resume_file_keys(session, profile_id=profile_id)


def encode_cursor(created_at: datetime, record_id: uuid.UUID) -> str:
    """Opaque-курсор keyset-пагинации (created_at, id) — общий для resumes и facts."""
    payload = json.dumps({"at": created_at.isoformat(), "id": str(record_id)})
    return base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii").rstrip("=")


def decode_cursor(cursor: str | None) -> tuple[datetime, uuid.UUID] | None:
    """Opaque-курсор → (created_at, id); битый курсор → 422 validation_error."""
    if not cursor:
        return None
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
        created_at = datetime.fromisoformat(str(payload["at"]))
        return created_at, uuid.UUID(str(payload["id"]))
    except (ValueError, KeyError, TypeError, binascii.Error) as exc:
        raise ValidationError(
            code="validation_error",
            details={"errors": [{"loc": ["cursor"], "msg": "invalid cursor"}]},
        ) from exc


async def list_resumes(
    session: AsyncSession, *, user_id: uuid.UUID, limit: int, cursor: str | None
) -> tuple[list[Resume], str | None]:
    """Список владельца (keyset, новые первыми) + курсор следующей страницы или None."""
    before = decode_cursor(cursor)
    rows = await repository.list_resumes_page(
        session, user_id=user_id, limit=limit + 1, before=before
    )
    has_more = len(rows) > limit
    next_cursor = (
        encode_cursor(rows[limit - 1].created_at, rows[limit - 1].id) if has_more else None
    )
    return rows[:limit], next_cursor


async def build_facts_summary(session: AsyncSession, resume_id: uuid.UUID) -> dict[str, Any]:
    """factsSummary: total, по статусам (draft/confirmed/rejected) и по типам."""
    counts = await repository.facts_summary(session, resume_id)
    by_type: dict[str, int] = {}
    statuses = {"draft": 0, "confirmed": 0, "rejected": 0}
    for (status, fact_type), count in counts.items():
        by_type[fact_type] = by_type.get(fact_type, 0) + count
        if status in statuses:
            statuses[status] += count
    return {"total": sum(counts.values()), **statuses, "byType": by_type}


async def get_resume_file(
    session: AsyncSession,
    storage: Storage,
    settings: Settings,
    *,
    user_id: uuid.UUID,
    resume_id: uuid.UUID,
) -> tuple[str, int, Resume]:
    """Presigned URL только владельцу (проверка владения до выдачи), TTL ≤ 900 (SECURITY §3.5)."""
    resume = await get_resume(session, user_id=user_id, resume_id=resume_id)
    ttl = min(settings.storage_presign_ttl, _PRESIGN_TTL_CAP_SECONDS)
    url = await storage.presign_get(resume.file_key, ttl_seconds=ttl)
    return url, ttl, resume


async def delete_resume(
    session: AsyncSession, *, user_id: uuid.UUID, resume_id: uuid.UUID, request_id: str | None
) -> str:
    """DELETE: confirmed-факты переживают (Q-8), draft — каскад; ЯВНЫЙ commit.

    Возвращает S3-ключ: объект удаляется вызывающим ПОСЛЕ коммита (best-effort).
    """
    resume = await get_resume(session, user_id=user_id, resume_id=resume_id)
    file_key = resume.file_key
    kept = await repository.delete_resume(session, user_id=user_id, resume_id=resume_id)
    await append_audit(
        session,
        user_id=user_id,
        action="resume.deleted",
        resource_type="resume",
        resource_id=resume_id,
        request_id=request_id,
        context={"factsKept": kept},
    )
    await session.commit()
    return file_key


async def delete_object_best_effort(storage: Storage, key: str) -> None:
    """Background: удалить объект из S3; неудача — WARNING (повтор — команда чистки)."""
    try:
        await storage.delete_object(key)
    except StorageError:
        _LOGGER.warning("resume_object_delete_failed", key=key)


async def request_reparse(
    session: AsyncSession, *, user_id: uuid.UUID, resume_id: uuid.UUID, request_id: str | None
) -> Resume:
    """Reparse: атомарный claim parsed|failed → parsing; идёт parse → ConflictError (409)."""
    resume = await get_resume(session, user_id=user_id, resume_id=resume_id)
    claimed = await repository.claim_reparse(session, user_id=user_id, resume_id=resume_id)
    if claimed is None:
        raise ConflictError(details={"status": resume.status})
    await append_audit(
        session,
        user_id=user_id,
        action="resume.reparse_requested",
        resource_type="resume",
        resource_id=resume_id,
        request_id=request_id,
    )
    await session.commit()
    return claimed
