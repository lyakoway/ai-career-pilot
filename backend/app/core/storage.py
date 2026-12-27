"""S3/MinIO-хранилище (STAGE_2_PLAN §11, SECURITY §4).

Приватный bucket, SSE-S3 (включается storage-bootstrap), presigned GET
TTL <= 900 c (fail-fast в Settings), ключи users/{uid}/... генерирует сервер.
Логируются ключи (uid — внутренний идентификатор, не PII), но никогда —
presigned URL (он даёт доступ) и секреты.
"""

from typing import Any, Protocol

import structlog
from aioboto3 import Session as Aioboto3Session  # type: ignore[import-untyped]
from botocore.config import Config  # type: ignore[import-untyped]

from app.core.config import Settings
from app.core.storage_errors import (
    StorageAccessDeniedError,
    StorageNotFoundError,
    StorageUnavailableError,
)

__all__ = ["S3Storage", "Storage", "build_storage"]

_LOGGER = structlog.get_logger("storage")


def _translate(operation: str, key: str, exc: Exception) -> Exception:
    """Маппинг botocore-ошибок в доменные; вызывающий делает raise ... from exc."""
    response = getattr(exc, "response", None) or {}
    code = response.get("Error", {}).get("Code", "")
    if code in ("NoSuchKey", "404", "NoSuchBucket"):
        return StorageNotFoundError(f"storage: {operation} failed: not found ({key})")
    if code in ("AccessDenied", "InvalidAccessKeyId", "SignatureDoesNotMatch"):
        return StorageAccessDeniedError(f"storage: {operation} failed: access denied ({key})")
    return StorageUnavailableError(f"storage: {operation} failed ({key})")


class S3Storage:
    """Реализация Storage через aioboto3 (S3-совместимый API MinIO)."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._session = Aioboto3Session(
            aws_access_key_id=settings.storage_access_key,
            aws_secret_access_key=settings.storage_secret_key,
            region_name=settings.storage_region,
        )

    def _client(self) -> Any:
        # aioboto3 не типизирует client(); Any — осознанный компромисс (S2.2).
        # SigV4 явно: presigned URL в формате X-Amz-* (MinIO рекомендует SigV4);
        # path-style addressing — endpoint IP/localhost не поддерживает virtual-host.
        return self._session.client(
            "s3",
            endpoint_url=self._settings.storage_endpoint,
            config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
        )

    async def put_object(self, key: str, data: bytes, content_type: str) -> None:
        try:
            async with self._client() as client:
                await client.put_object(
                    Bucket=self._settings.storage_bucket,
                    Key=key,
                    Body=data,
                    ContentType=content_type,
                )
        except Exception as exc:
            raise _translate("put_object", key, exc) from exc
        _LOGGER.info("storage_put", key=key, size=len(data))

    async def get_object(self, key: str) -> bytes:
        try:
            async with self._client() as client:
                response = await client.get_object(Bucket=self._settings.storage_bucket, Key=key)
                return bytes(await response["Body"].read())
        except Exception as exc:
            raise _translate("get_object", key, exc) from exc

    async def presign_get(self, key: str, ttl_seconds: int = 900) -> str:
        if ttl_seconds > 900:
            msg = "presign TTL must be <= 900 seconds (SECURITY §4)"
            raise ValueError(msg)
        try:
            async with self._client() as client:
                url = await client.generate_presigned_url(
                    "get_object",
                    Params={"Bucket": self._settings.storage_bucket, "Key": key},
                    ExpiresIn=ttl_seconds,
                )
        except Exception as exc:
            raise _translate("presign_get", key, exc) from exc
        _LOGGER.info("storage_presign", key=key, ttl=ttl_seconds)
        return str(url)

    async def delete_object(self, key: str) -> None:
        try:
            async with self._client() as client:
                await client.delete_object(Bucket=self._settings.storage_bucket, Key=key)
        except Exception as exc:
            raise _translate("delete_object", key, exc) from exc
        _LOGGER.info("storage_delete", key=key)

    async def delete_prefix(self, prefix: str) -> int:
        """Удалить все объекты с префиксом; вернуть количество (list+delete батчами)."""
        deleted = 0
        try:
            async with self._client() as client:
                paginator = client.get_paginator("list_objects_v2")
                async for page in paginator.paginate(
                    Bucket=self._settings.storage_bucket, Prefix=prefix
                ):
                    objects = page.get("Contents", [])
                    if not objects:
                        continue
                    result = await client.delete_objects(
                        Bucket=self._settings.storage_bucket,
                        Delete={
                            "Objects": [{"Key": obj["Key"]} for obj in objects],
                            "Quiet": True,
                        },
                    )
                    deleted += len(objects) - len(result.get("Errors", []))
        except Exception as exc:
            raise _translate("delete_prefix", prefix, exc) from exc
        _LOGGER.info("storage_delete_prefix", prefix=prefix, deleted=deleted)
        return deleted

    async def ensure_bucket(self) -> None:
        """Создать bucket (идемпотентно) и включить SSE-S3 default encryption."""
        bucket = self._settings.storage_bucket
        sse_enabled = False
        try:
            async with self._client() as client:
                try:
                    await client.head_bucket(Bucket=bucket)
                except Exception as head_exc:
                    code = getattr(head_exc, "response", {}).get("Error", {}).get("Code", "")
                    if code not in ("404", "NoSuchBucket"):
                        raise
                    create_params: dict[str, Any] = {"Bucket": bucket}
                    if self._settings.storage_region != "us-east-1":
                        create_params["CreateBucketConfiguration"] = {
                            "LocationConstraint": self._settings.storage_region
                        }
                    await client.create_bucket(**create_params)
                try:
                    await client.put_bucket_encryption(
                        Bucket=bucket,
                        ServerSideEncryptionConfiguration={
                            "Rules": [
                                {"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}
                            ]
                        },
                    )
                    sse_enabled = True
                except Exception as sse_exc:
                    # MinIO без настроенного KES отвечает NotImplemented на SSE-S3
                    # (требуется KMS). SSE остаётся ОБЯЗАТЕЛЬНЫМ контрактом для
                    # облачного S3 в production; для dev-MinIO — best-effort и
                    # предупреждение (шифрование диска хоста остаётся активным слоем).
                    code = getattr(sse_exc, "response", {}).get("Error", {}).get("Code", "")
                    if code == "NotImplemented":
                        _LOGGER.warning(
                            "storage_sse_not_implemented_by_endpoint",
                            bucket=bucket,
                            hint="dev MinIO without KES; production S3 must support SSE-S3",
                        )
                    else:
                        raise
        except Exception as exc:
            if isinstance(exc, StorageUnavailableError):
                raise
            raise StorageUnavailableError(f"storage: ensure_bucket failed for {bucket}") from exc
        _LOGGER.info("storage_bucket_ready", bucket=bucket, sse_enabled=sse_enabled)


class Storage(Protocol):
    """Контракт хранилища: S3Storage в проде, FakeStorage в тестах (S2.3b)."""

    async def put_object(self, key: str, data: bytes, content_type: str) -> None: ...

    async def get_object(self, key: str) -> bytes: ...

    async def presign_get(self, key: str, ttl_seconds: int = 900) -> str: ...

    async def delete_object(self, key: str) -> None: ...

    async def delete_prefix(self, prefix: str) -> int: ...

    async def ensure_bucket(self) -> None: ...


def build_storage(settings: Settings) -> S3Storage:
    """Фабрика storage-инстанса (lifespan приложения, S2.3+)."""
    return S3Storage(settings)
