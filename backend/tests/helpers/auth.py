"""Хелперы интеграционных тестов API: настройки, access-токен, посев данных.

Инвариант: посев выполняется в СВОЁМ engine (отдельный event loop для sync-теста) —
движок TestClient нельзя делить с asyncio.run (asyncpg: «attached to a different loop»).
"""

import asyncio
import uuid
from collections.abc import Awaitable, Callable

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.db import create_db_engine, create_session_factory
from app.core.security.jwt import encode_access
from app.core.security.passwords import hash_password
from app.modules.identity import repository as identity_repo
from app.modules.resume_intelligence import repository as resumes_repo

TEST_JWT_SECRET = "integration-test-jwt-secret-0123456789abcdef"


def test_settings(pg: dict[str, str], **overrides: object) -> Settings:
    return Settings(
        _env_file=None,
        database_url=pg["app"],
        redis_url="redis://localhost:6379/0",
        jwt_secret=TEST_JWT_SECRET,
        ratelimit_hmac_key="integration-test-hmac-key-0123456789abcdef",
        **overrides,  # type: ignore[arg-type]
    )


def make_token(user_id: uuid.UUID) -> str:
    return encode_access(user_id, "ru", 900, secret=TEST_JWT_SECRET)


def auth(user_id: uuid.UUID) -> dict[str, str]:
    return {"Authorization": f"Bearer {make_token(user_id)}"}


def run_with_session[T](pg: dict[str, str], operation: Callable[[AsyncSession], Awaitable[T]]) -> T:
    """Выполнить операцию с сессией cp_app в отдельном engine; commit при успехе."""

    async def _run() -> T:
        engine = create_db_engine(pg["app"])
        try:
            async with create_session_factory(engine)() as session:
                result = await operation(session)
                await session.commit()
                return result
        finally:
            await engine.dispose()

    return asyncio.run(_run())


def seed_user(pg: dict[str, str], email: str) -> uuid.UUID:
    async def operation(session: AsyncSession) -> uuid.UUID:
        user = await identity_repo.create_user(
            session, email=email, password_hash=hash_password("Str0ng-Passw0rd-Example")
        )
        return user.id

    return run_with_session(pg, operation)


def seed_fact(pg: dict[str, str], **fields: object) -> uuid.UUID:
    async def operation(session: AsyncSession) -> uuid.UUID:
        fact = await resumes_repo.create_fact(session, **fields)  # type: ignore[arg-type]
        return fact.id

    return run_with_session(pg, operation)
