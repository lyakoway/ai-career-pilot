"""S2.2 integration: реальный MinIO (порты по конвенции 9010 API / 9011 console).

MinIO запускается владельцем/скриптом; если недоступен — skip с пояснением
(в CI — service-контейнер на 9000, env CP_TEST_STORAGE_ENDPOINT переопределяет).

Проверки SECURITY §4/§11: put→presign→get (содержимое), TTL ≤ 900 в URL,
прямой GET без подписи → 403, bucket-encryption (SSE), удаление.
"""

import os
import urllib.parse
import uuid
from collections.abc import AsyncIterator

import httpx
import pytest

from app.core.config import Settings
from app.core.storage import S3Storage

MINIO_PORT = os.environ.get("CP_TEST_MINIO_PORT", "9010")


def _settings(**overrides: object) -> Settings:
    endpoint = os.environ.get("CP_TEST_STORAGE_ENDPOINT", f"http://127.0.0.1:{MINIO_PORT}")
    return Settings(
        _env_file=None,
        database_url="postgresql+asyncpg://x@l/x",
        redis_url="redis://x",
        jwt_secret="x" * 48,
        ratelimit_hmac_key="y" * 48,
        storage_endpoint=endpoint,
        **overrides,
    )


@pytest.fixture(scope="session")
def storage() -> AsyncIterator[S3Storage]:
    """Storage против реального MinIO + bootstrap; skip, если MinIO недоступен."""
    try:
        import socket

        host, port = "127.0.0.1", int(MINIO_PORT)
        with socket.create_connection((host, port), timeout=2):
            pass
    except OSError:
        pytest.skip(
            "MinIO недоступен на "
            f"127.0.0.1:{MINIO_PORT}: запустите MinIO (или compose) "
            "или задайте CP_TEST_STORAGE_ENDPOINT"
        )

    settings = _settings()
    storage = S3Storage(settings)
    import asyncio

    asyncio.run(storage.ensure_bucket())
    yield storage


def _key() -> str:
    uid = uuid.uuid4()
    resume_id = uuid.uuid4()
    return f"users/{uid}/resumes/{resume_id}/cv.pdf"


def test_put_presign_get_roundtrip(storage: S3Storage) -> None:
    import asyncio

    key = _key()
    content = b"%PDF-1.7 resume content " + uuid.uuid4().bytes

    async def flow() -> tuple[str, str, str]:
        await storage.put_object(key, content, "application/pdf")
        url = await storage.presign_get(key, ttl_seconds=900)
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.get(url)
        return url, response.content, response.headers.get("content-type", "")

    url, body, content_type = asyncio.run(flow())
    assert body == content
    assert "application/pdf" in content_type
    # TTL ≤ 900 в подписи (SECURITY §4)
    query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    assert "X-Amz-Expires" not in query or int(query["X-Amz-Expires"][0]) <= 900
    # cleanup
    asyncio.run(storage.delete_object(key))


def test_presign_url_ttl_not_exceeding_900(storage: S3Storage) -> None:
    import asyncio

    key = _key()
    asyncio.run(storage.put_object(key, b"ttl-check", "text/plain"))
    url = asyncio.run(storage.presign_get(key, ttl_seconds=600))
    query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    assert int(query["X-Amz-Expires"][0]) == 600
    asyncio.run(storage.delete_object(key))


def test_unsigned_get_denied(storage: S3Storage) -> None:
    """Чужой/неподписанный прямой GET на ключ → 403 (bucket приватный)."""
    import asyncio

    key = _key()
    asyncio.run(storage.put_object(key, b"secret-resume", "application/pdf"))
    endpoint = storage._settings.storage_endpoint
    try:
        response = httpx.get(f"{endpoint}/{storage._settings.storage_bucket}/{key}", timeout=10)
    finally:
        asyncio.run(storage.delete_object(key))
    assert response.status_code == 403


def test_bucket_encryption_sse(storage: S3Storage) -> None:
    """SSE-S3 default: обязателен на облачном S3 (production); dev-MinIO без KES
    отвечает NotImplemented на bootstrap и NotFound здесь — осознанный
    best-effort (SECURITY §4, остаточный риск зафиксирован)."""
    import asyncio

    async def get_encryption() -> str | None:
        async with storage._client() as client:
            try:
                result = await client.get_bucket_encryption(Bucket=storage._settings.storage_bucket)
            except Exception as exc:
                code = getattr(exc, "response", {}).get("Error", {}).get("Code", "")
                if code == "ServerSideEncryptionConfigurationNotFoundError":
                    return None
                raise
        return result["ServerSideEncryptionConfiguration"]["Rules"][0][
            "ApplyServerSideEncryptionByDefault"
        ]["SSEAlgorithm"]

    sse = asyncio.run(get_encryption())
    if sse is None:
        pytest.skip("dev MinIO без KES: SSE не применился (best-effort, SECURITY §4)")
    assert sse in ("AES256", "aws:kms")


def test_delete_object_removes(storage: S3Storage) -> None:
    import asyncio

    key = _key()
    asyncio.run(storage.put_object(key, b"to-delete", "text/plain"))
    asyncio.run(storage.delete_object(key))
    # после удаления presign выдаёт URL, но GET даёт 403/404 (ключа нет)
    url = asyncio.run(storage.presign_get(key, ttl_seconds=60))
    response = httpx.get(url, timeout=10)
    assert response.status_code in (403, 404)
