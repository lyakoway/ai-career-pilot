"""Зависимости resume_intelligence: storage + ре-экспорт auth-зависимостей identity."""

from typing import Annotated

from fastapi import Depends, Request

from app.core.errors import ValidationError
from app.core.storage import Storage
from app.modules.identity.api.deps import AppSettings, CurrentUser, DbSession
from app.modules.resume_intelligence.files import MAX_UPLOAD_BYTES, MULTIPART_OVERHEAD_BYTES

__all__ = [
    "AppSettings",
    "CurrentUser",
    "DbSession",
    "StorageDep",
    "assert_upload_content_length",
]


def get_storage(request: Request) -> Storage:
    storage: Storage = request.app.state.storage
    return storage


StorageDep = Annotated[Storage, Depends(get_storage)]


def assert_upload_content_length(request: Request) -> None:
    """Отказ ДО чтения тела: Content-Length больше лимита + запас на multipart → 422."""
    length = request.headers.get("content-length")
    if (
        length is not None
        and length.isdigit()
        and int(length) > MAX_UPLOAD_BYTES + MULTIPART_OVERHEAD_BYTES
    ):
        raise ValidationError(code="upload_too_large")
