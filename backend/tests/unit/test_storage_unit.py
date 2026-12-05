"""S2.2 unit: S3Storage поверх fake-клиента (AsyncMock) — put/presign/delete/ошибки.

Stubber botocore несовместим с lazy-клиентом aioboto3 (ClientCreatorContext без
meta до входа в контекст), поэтому unit-уровень — AsyncMock клиента; точный
маппинг кодов ошибок и SSE — integration (test_storage.py, реальный MinIO).
"""

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from botocore.exceptions import ClientError

from app.core.config import Settings
from app.core.storage import S3Storage, build_storage
from app.core.storage_errors import (
    StorageNotFoundError,
    StorageUnavailableError,
)

BUCKET = "careerpilot-private"
KEY = "users/0192/resumes/0193/cv.pdf"


def _settings(**overrides: object) -> Settings:
    return Settings(
        _env_file=None,
        database_url="postgresql+asyncpg://x@l/x",
        redis_url="redis://x",
        jwt_secret="x" * 48,
        ratelimit_hmac_key="y" * 48,
        **overrides,
    )


class _FakeClientWrapper:
    """Обёртка async-with вокруг fake-клиента (dunder'ы — на классе, не instance)."""

    def __init__(self, client: Any) -> None:
        self._client_obj = client

    async def __aenter__(self) -> Any:
        return self._client_obj

    async def __aexit__(self, *args: object) -> None:
        return None


def _fake_client(**methods: Any) -> _FakeClientWrapper:
    """Fake aioboto3-клиента: async-методы задаются именами (AsyncMock)."""
    client = SimpleNamespace()
    for name, impl in methods.items():
        setattr(client, name, impl)
    return _FakeClientWrapper(client)


def _storage_with_client(fake: _FakeClientWrapper) -> S3Storage:
    storage = S3Storage(_settings())
    storage._client = lambda: fake  # type: ignore[method-assign]
    return storage


def _client_error(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": code}}, "Operation")


def test_build_storage_returns_s3() -> None:
    assert isinstance(build_storage(_settings()), S3Storage)


async def test_put_object_calls_s3_with_params() -> None:
    put_object = AsyncMock()
    storage = _storage_with_client(_fake_client(put_object=put_object))
    await storage.put_object(KEY, b"resume-bytes", "application/pdf")
    put_object.assert_awaited_once_with(
        Bucket=BUCKET, Key=KEY, Body=b"resume-bytes", ContentType="application/pdf"
    )


async def test_presign_returns_url_and_respects_ttl() -> None:
    generate_presigned_url = AsyncMock(return_value="https://signed.example/obj")
    storage = _storage_with_client(_fake_client(generate_presigned_url=generate_presigned_url))
    url = await storage.presign_get(KEY, ttl_seconds=600)
    assert url == "https://signed.example/obj"
    generate_presigned_url.assert_awaited_once_with(
        "get_object",
        Params={"Bucket": BUCKET, "Key": KEY},
        ExpiresIn=600,
    )


def test_presign_ttl_over_900_rejected_without_client_call() -> None:
    """SECURITY §4: TTL > 900 отклоняется fail-fast до обращения к хранилищу."""
    generate_presigned_url = AsyncMock()
    storage = _storage_with_client(_fake_client(generate_presigned_url=generate_presigned_url))
    with pytest.raises(ValueError, match="<= 900"):
        import asyncio

        asyncio.run(storage.presign_get(KEY, ttl_seconds=901))
    generate_presigned_url.assert_not_awaited()


async def test_delete_object() -> None:
    delete_object = AsyncMock()
    storage = _storage_with_client(_fake_client(delete_object=delete_object))
    await storage.delete_object(KEY)
    delete_object.assert_awaited_once_with(Bucket=BUCKET, Key=KEY)


async def test_not_found_maps_to_storage_not_found() -> None:
    delete_object = AsyncMock(side_effect=_client_error("NoSuchKey"))
    storage = _storage_with_client(_fake_client(delete_object=delete_object))
    with pytest.raises(StorageNotFoundError):
        await storage.delete_object(KEY)


async def test_service_error_maps_to_unavailable() -> None:
    put_object = AsyncMock(side_effect=_client_error("ServiceUnavailable"))
    storage = _storage_with_client(_fake_client(put_object=put_object))
    with pytest.raises(StorageUnavailableError):
        await storage.put_object(KEY, b"x", "application/pdf")
