"""Трассировка LLM (S2.6, ADR-011 / AI_DESIGN §9): fail-open, STRICT, без user_id.

Граница: LLMClient и пайплайн знают только Protocol Tracer; про Langfuse знает
только адаптер (часть B, ⛔ 5.4). SafeTracer гарантирует: ошибка/таймаут внутреннего
трейсера → WARNING + счётчик, наружу ничего не бросается, id остаются None.
"""

import asyncio
import time
from collections.abc import Mapping
from typing import Any, Protocol

import structlog

from app.llm.masking import mask_text

__all__ = [
    "MASKED_CONTENT_MAX_CHARS",
    "TRACE_TIMEOUT_SECONDS",
    "NullTracer",
    "SafeTracer",
    "Tracer",
    "mask_content",
]

TRACE_TIMEOUT_SECONDS = 2.0
MASKED_CONTENT_MAX_CHARS = 2000

_LOGGER = structlog.get_logger("llm.tracing")


class Tracer(Protocol):
    """Контракт трейсера для LLMClient и пайплайна; id — str | None."""

    async def start_trace(
        self, *, name: str, session_id: str | None, metadata: Mapping[str, Any]
    ) -> str | None: ...

    async def start_span(
        self, *, trace_id: str | None, name: str, metadata: Mapping[str, Any]
    ) -> str | None: ...

    async def end_span(
        self, *, span_id: str | None, status: str, metadata: Mapping[str, Any]
    ) -> None: ...

    async def end_trace(self, *, trace_id: str | None, metadata: Mapping[str, Any]) -> None: ...

    async def shutdown(self) -> None: ...


def mask_content(text: str) -> str:
    """DEBUG_CONTENT: маскированный контент, срез до лимита (секретов не бывает)."""
    return mask_text(text)[:MASKED_CONTENT_MAX_CHARS]


class NullTracer:
    """Трейсинг выключен: все методы no-op, id — None."""

    async def start_trace(
        self, *, name: str, session_id: str | None, metadata: Mapping[str, Any]
    ) -> str | None:
        return None

    async def start_span(
        self, *, trace_id: str | None, name: str, metadata: Mapping[str, Any]
    ) -> str | None:
        return None

    async def end_span(
        self, *, span_id: str | None, status: str, metadata: Mapping[str, Any]
    ) -> None:
        return None

    async def end_trace(self, *, trace_id: str | None, metadata: Mapping[str, Any]) -> None:
        return None

    async def shutdown(self) -> None:
        return None


class SafeTracer:
    """Fail-open обёртка: таймаут + подавление ошибок внутреннего трейсера.

    Никогда не бросает; неудача → WARNING + счётчик dropped_events.
    """

    def __init__(self, inner: Tracer | None) -> None:
        self._inner = inner
        self.dropped_events = 0

    async def _run(self, coro: Any) -> Any:
        started = time.perf_counter()
        try:
            return await asyncio.wait_for(coro, timeout=TRACE_TIMEOUT_SECONDS)
        except Exception as exc:
            self.dropped_events += 1
            _LOGGER.warning(
                "tracer_event_dropped",
                dropped=self.dropped_events,
                error=type(exc).__name__,
                elapsed_ms=int((time.perf_counter() - started) * 1000),
            )
            return None

    def _clean(self, value: Any) -> str | None:
        return value if isinstance(value, str) else None

    async def start_trace(
        self, *, name: str, session_id: str | None, metadata: Mapping[str, Any]
    ) -> str | None:
        if self._inner is None:
            return None
        return self._clean(
            await self._run(
                self._inner.start_trace(name=name, session_id=session_id, metadata=metadata)
            )
        )

    async def start_span(
        self, *, trace_id: str | None, name: str, metadata: Mapping[str, Any]
    ) -> str | None:
        if self._inner is None:
            return None
        return self._clean(
            await self._run(self._inner.start_span(trace_id=trace_id, name=name, metadata=metadata))
        )

    async def end_span(
        self, *, span_id: str | None, status: str, metadata: Mapping[str, Any]
    ) -> None:
        if self._inner is None:
            return None
        await self._run(self._inner.end_span(span_id=span_id, status=status, metadata=metadata))
        return None

    async def end_trace(self, *, trace_id: str | None, metadata: Mapping[str, Any]) -> None:
        if self._inner is None:
            return None
        await self._run(self._inner.end_trace(trace_id=trace_id, metadata=metadata))
        return None

    async def shutdown(self) -> None:
        if self._inner is None:
            return None
        await self._run(self._inner.shutdown())
        return None


def build_tracer(settings: Any) -> Tracer:
    """Ключи не заданы (или адаптер ещё не подключён) → NullTracer: продукт прежний.

    Часть B (S2.6, ⛔ 5.4) подключит LangfuseTracer как inner при заданной паре ключей.
    """
    if settings.langfuse_public_key and settings.langfuse_secret_key:
        _LOGGER.warning(
            "langfuse_keys_present_but_adapter_missing",
            detail="S2.6 part B (LangfuseTracer) not implemented yet; tracing disabled",
        )
    return NullTracer()
