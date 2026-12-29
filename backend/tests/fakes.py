"""Фейки зависимостей для тестов /ready (Protocol-ы из core.readiness)."""

from typing import Any


class FakeConnection:
    """Соответствует AsyncConnection в объёме readiness (execute)."""

    def __init__(self, healthy: bool) -> None:
        self._healthy = healthy

    async def execute(self, statement: Any) -> Any:
        if not self._healthy:
            raise RuntimeError("database is down")
        return None


class _ConnectContext:
    def __init__(self, healthy: bool) -> None:
        self._healthy = healthy

    async def __aenter__(self) -> FakeConnection:
        if not self._healthy:
            raise RuntimeError("database connect failed")
        return FakeConnection(self._healthy)

    async def __aexit__(self, *args: object) -> None:
        return None


class FakeEngine:
    """Соответствует Protocol DatabaseGateway: connect() -> async context."""

    def __init__(self, healthy: bool = True) -> None:
        self.healthy = healthy

    def connect(self) -> _ConnectContext:
        return _ConnectContext(self.healthy)


class FakeRedis:
    """Соответствует Protocol RedisGateway: ping()."""

    def __init__(self, healthy: bool = True) -> None:
        self.healthy = healthy

    async def ping(self) -> Any:
        if not self.healthy:
            raise RuntimeError("redis is down")
        return True


class FakeStorage:
    """Соответствует Protocol Storage (S2.3b): in-memory, без сети."""

    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str]] = {}
        self.presigned: list[tuple[str, int]] = []
        self.deleted: list[str] = []
        self.deleted_prefixes: list[str] = []
        self.fail_put: Exception | None = None

    async def put_object(self, key: str, data: bytes, content_type: str) -> None:
        if self.fail_put is not None:
            raise self.fail_put
        self.objects[key] = (data, content_type)

    async def get_object(self, key: str) -> bytes:
        if key not in self.objects:
            from app.core.storage_errors import StorageNotFoundError

            raise StorageNotFoundError(f"storage: fake missing {key}")
        return self.objects[key][0]

    async def presign_get(self, key: str, ttl_seconds: int = 900) -> str:
        self.presigned.append((key, ttl_seconds))
        return f"https://fake-storage.test/{key}?ttl={ttl_seconds}"

    async def delete_object(self, key: str) -> None:
        self.objects.pop(key, None)
        self.deleted.append(key)

    async def delete_prefix(self, prefix: str) -> int:
        self.deleted_prefixes.append(prefix)
        keys = [key for key in self.objects if key.startswith(prefix)]
        for key in keys:
            del self.objects[key]
        return len(keys)

    async def ensure_bucket(self) -> None:
        return None
