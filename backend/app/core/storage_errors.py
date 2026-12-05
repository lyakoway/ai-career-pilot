"""Ошибки объектного хранилища (S3/MinIO). Доменные — не HTTP; маппинг в HTTP
выполняет service-слой (S2.3)."""

from app.core.errors import AppError

__all__ = [
    "StorageAccessDeniedError",
    "StorageError",
    "StorageNotFoundError",
    "StorageUnavailableError",
]


class StorageError(AppError):
    code = "storage_error"
    http_status = 500


class StorageNotFoundError(StorageError):
    code = "storage_not_found"
    http_status = 404


class StorageAccessDeniedError(StorageError):
    code = "storage_access_denied"
    http_status = 403


class StorageUnavailableError(StorageError):
    code = "external_service_error"
    http_status = 503
