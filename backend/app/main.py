"""Фабрика FastAPI-приложения CareerPilot AI.

Слои (core, modules/*) подключаются по мере подэтапов; после S1.1 приложение
включает: конфигурацию (fail-fast), структурное логирование, middleware
(RequestID -> AccessLog -> SecurityHeaders), единую обработку ошибок (ru/en),
/health (liveness) и /ready (readiness: PostgreSQL + Redis).
Зависимости (engine/redis) можно инжектировать — тесты передают фейки.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import redis.asyncio as redis_asyncio
import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.config import Settings, get_settings
from app.core.db import create_db_engine, create_session_factory
from app.core.errors import AppError
from app.core.i18n import parse_accept_language, translate
from app.core.logging import configure_logging
from app.core.middleware import (
    AccessLogMiddleware,
    RequestIDMiddleware,
    SecurityHeadersMiddleware,
)
from app.core.ratelimit import RedisRateLimiter
from app.core.readiness import RedisGateway, check_readiness
from app.core.storage import Storage, build_storage
from app.llm.client import LLMClient, build_llm_client
from app.llm.providers.base import Provider
from app.llm.tracing import SafeTracer, Tracer, build_tracer
from app.modules.career_profile.api.router import router as career_profiles_router
from app.modules.identity.api.router import router as identity_router
from app.modules.resume_intelligence.analyzer.heuristic import HeuristicProvider
from app.modules.resume_intelligence.analyzer.pipeline import get_skills
from app.modules.resume_intelligence.api.facts_router import router as facts_router
from app.modules.resume_intelligence.api.router import router as resumes_router
from app.modules.resume_intelligence.pipeline import mark_interrupted_resumes_failed

OPENAPI_URL = "/api/openapi.json"

_logger = structlog.get_logger("app")

# Маппинг стандартных HTTP-статусов на стабильные коды ошибок (API_SPEC §8).
_HTTP_STATUS_TO_CODE = {
    400: "validation_error",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    409: "conflict",
    422: "validation_error",
    429: "rate_limited",
}


def _error_body(
    request: Request, code: str, message: str, details: dict[str, Any]
) -> dict[str, Any]:
    """Единый формат ошибки; requestId приходит из RequestID-middleware."""
    return {
        "error": {
            "code": code,
            "message": message,
            "details": details,
            "requestId": getattr(request.state, "request_id", ""),
        }
    }


def _register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        lang = parse_accept_language(request.headers.get("accept-language"))
        message = exc.message or translate(exc.code, lang)
        return JSONResponse(
            status_code=exc.http_status,
            content=_error_body(request, exc.code, message, exc.details),
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        lang = parse_accept_language(request.headers.get("accept-language"))
        details = {"errors": [{"loc": list(e["loc"]), "msg": e["msg"]} for e in exc.errors()]}
        return JSONResponse(
            status_code=422,
            content=_error_body(
                request, "validation_error", translate("validation_error", lang), details
            ),
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        lang = parse_accept_language(request.headers.get("accept-language"))
        code = _HTTP_STATUS_TO_CODE.get(exc.status_code, "internal_error")
        message = exc.detail if isinstance(exc.detail, str) else translate(code, lang)
        return JSONResponse(
            status_code=exc.status_code,
            content=_error_body(request, code, message, {}),
        )

    @app.exception_handler(Exception)
    async def handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
        # Наружу — обезличенно; полный трейс — только в лог (SECURITY §6).
        _logger.error("unhandled_exception", error=str(exc), exc_info=True)
        lang = parse_accept_language(request.headers.get("accept-language"))
        return JSONResponse(
            status_code=500,
            content=_error_body(request, "internal_error", translate("internal_error", lang), {}),
        )


def _module_providers(settings: Settings) -> dict[str, Provider]:
    """Провайдеры, живущие в модулях: heuristic — rule-based, вызовов LLM нет (S2.4c).

    Регистрируется только если роль extraction реально ссылается на него; иначе
    реестр не загрязняется. app/llm модули не знает (X1 R2) — соединяет composition root.
    """
    uses_heuristic = any(
        entry.strip().startswith("heuristic:")
        for entry in settings.llm_roles__extraction.split(",")
    )
    if not uses_heuristic:
        return {}
    _logger.warning(
        "llm_role_uses_rule_based_provider", role="extraction", provider=HeuristicProvider.name
    )
    return {HeuristicProvider.name: HeuristicProvider(catalog=get_skills())}


def create_app(
    settings: Settings | None = None,
    db_engine: Any | None = None,
    redis_client: RedisGateway | None = None,
    rate_limiter: Any | None = None,
    storage: Storage | None = None,
    llm_client: LLMClient | None = None,
    tracer: Tracer | None = None,
) -> FastAPI:
    """Собрать приложение; зависимости инжектируемы для тестов."""
    app_settings = settings or get_settings()
    configure_logging(app_settings)

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI) -> AsyncIterator[None]:
        # Неинжектированные зависимости создаём и закрываем сами (owned_*);
        # инжектированные (тестовые фейки) принадлежат вызывающему — не трогаем.
        engine: Any = db_engine
        client: RedisGateway
        owned_engine = None
        owned_redis = None
        if engine is None:
            owned_engine = create_db_engine(app_settings.database_url)
            engine = owned_engine
        if redis_client is None:
            owned_redis = redis_asyncio.from_url(app_settings.redis_url)  # type: ignore[no-untyped-call]
            client = owned_redis
        else:
            client = redis_client
        app_instance.state.db_engine = engine
        app_instance.state.redis_client = client
        app_instance.state.settings = app_settings
        app_instance.state.session_factory = create_session_factory(engine)
        # Redis-лимитер на общем redis-клиенте (S1.5); fail-closed внутри.
        # Инжектируемый (тесты) приоритетнее; client реальный — redis.Redis.
        app_instance.state.rate_limiter = (
            rate_limiter if rate_limiter is not None else RedisRateLimiter(client, app_settings)  # type: ignore[arg-type]
        )
        # S2.3b: хранилище и LLM-клиент инжектируемы (тесты — FakeStorage, Mock-кассеты)
        app_instance.state.storage = storage if storage is not None else build_storage(app_settings)
        app_instance.state.tracer = (
            tracer if tracer is not None else SafeTracer(build_tracer(app_settings))
        )
        app_instance.state.llm_client = (
            llm_client
            if llm_client is not None
            else build_llm_client(
                app_settings,
                extra_providers=_module_providers(app_settings),
                tracer=app_instance.state.tracer,
            )
        )
        if owned_engine is not None:
            # Watchdog (S2.4b, STAGE_2_PLAN §14): только когда приложение само владеет
            # engine (прод/локальный uvicorn); тесты инжектируют engine — не трогаем.
            try:
                interrupted = await mark_interrupted_resumes_failed(
                    app_instance.state.session_factory
                )
                if interrupted:
                    _logger.warning("resume_watchdog_marked_interrupted", count=interrupted)
            except Exception as exc:  # watchdog не может уронить старт приложения
                _logger.warning("resume_watchdog_failed", error=type(exc).__name__, exc_info=True)
        try:
            yield
        finally:
            try:
                await app_instance.state.tracer.shutdown()
            except Exception as exc:  # fail-open: shutdown не роняет приложение
                _logger.warning("tracer_shutdown_failed", error=type(exc).__name__)
            if owned_redis is not None:
                await owned_redis.aclose()
            if owned_engine is not None:
                await owned_engine.dispose()

    app = FastAPI(
        title="CareerPilot AI API",
        version="0.1.0",
        openapi_url=OPENAPI_URL,
        docs_url="/api/docs",
        lifespan=lifespan,
    )

    # Порядок add_middleware: последний добавленный — внешний.
    # Итоговый порядок (внешний -> внутренний): RequestID -> AccessLog -> SecurityHeaders.
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(AccessLogMiddleware)
    app.add_middleware(RequestIDMiddleware)

    _register_exception_handlers(app)
    app.include_router(identity_router)
    app.include_router(career_profiles_router)
    app.include_router(resumes_router)
    app.include_router(facts_router)

    @app.get("/health", tags=["system"])
    def health() -> dict[str, str]:
        """Liveness-проба: процесс жив; зависимости не проверяются."""
        return {"status": "ok"}

    @app.get("/ready", tags=["system"])
    async def ready() -> JSONResponse:
        """Readiness: SELECT 1 к PostgreSQL + PING к Redis; 503 при сбое любой."""
        report = await check_readiness(app.state.db_engine, app.state.redis_client)
        return JSONResponse(
            status_code=200 if report.ok else 503,
            content={
                "status": "ok" if report.ok else "unavailable",
                "checks": report.checks,
            },
        )

    return app


app = create_app()
