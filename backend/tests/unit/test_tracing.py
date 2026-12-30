"""Тесты S2.6 (часть A): Tracer Protocol, fail-open SafeTracer, STRICT-метаданные."""

import asyncio
import time
from typing import Any

import pytest

from app.core.config import Settings
from app.llm.client import LLMClient
from app.llm.providers.mock import MockProvider
from app.llm.tracing import (
    NullTracer,
    SafeTracer,
    build_tracer,
    mask_content,
)

SYSTEM = "You are a fact extractor."
USER = "Contact: dev@example.com. Python developer."
MODEL = "mock-extractor-v1"


class RecordingTracer:
    """Записывает все вызовы; ids детерминированы (для интеграционного теста)."""

    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.trace_ids: list[str | None] = []

    async def start_trace(
        self, *, name: str, session_id: str | None, metadata: dict[str, Any]
    ) -> str | None:
        self.events.append(("start_trace", {**metadata, "_name": name, "_session": session_id}))
        trace_id = f"trace-{len(self.trace_ids) + 1}"
        self.trace_ids.append(trace_id)
        return trace_id

    async def start_span(
        self, *, trace_id: str | None, name: str, metadata: dict[str, Any]
    ) -> str | None:
        self.events.append(("start_span", {**metadata, "_name": name, "_trace": trace_id}))
        return f"span-{len(self.events)}"

    async def end_span(self, *, span_id: str | None, status: str, metadata: dict[str, Any]) -> None:
        self.events.append(("end_span", {**metadata, "_id": span_id, "_status": status}))

    async def end_trace(self, *, trace_id: str | None, metadata: dict[str, Any]) -> None:
        self.events.append(("end_trace", {**metadata, "_id": trace_id}))

    async def shutdown(self) -> None:
        self.events.append(("shutdown", {}))

    def metadata_of(self, event: str) -> list[dict[str, Any]]:
        return [payload for kind, payload in self.events if kind == event]


class FailingTracer:
    def __init__(self) -> None:
        self.calls = 0

    def __getattr__(self, name: str) -> Any:
        async def _fail(*args: Any, **kwargs: Any) -> None:
            self.calls += 1
            raise RuntimeError("tracer down")

        return _fail


class HangingTracer:
    def __getattr__(self, name: str) -> Any:
        async def _hang(*args: Any, **kwargs: Any) -> None:
            await asyncio.sleep(10)

        return _hang


def _settings(**overrides: Any) -> Settings:
    return Settings(
        _env_file=None,
        database_url="postgresql+asyncpg://x@l/x",
        redis_url="redis://x",
        jwt_secret="x" * 48,
        ratelimit_hmac_key="y" * 48,
        **overrides,
    )


def _client(tracer: Any, **overrides: Any) -> LLMClient:
    mock = MockProvider()
    key = MockProvider.cassette_key(system=SYSTEM, user=USER, response_schema=None, model=MODEL)
    mock._cassettes[key] = "ok"
    return LLMClient(
        _settings(llm_roles__extraction=f"mock:{MODEL}", **overrides),
        {"mock": mock},
        tracer=tracer,
    )


def test_null_tracer_changes_nothing() -> None:
    client = _client(None)
    completion = asyncio.run(
        client.complete(role="extraction", system=SYSTEM, user=USER, prompt_version="p.v1")
    )
    assert completion.content == "ok"
    assert completion.trace_id is None


def test_null_tracer_instance_is_noop() -> None:
    tracer = NullTracer()
    assert asyncio.run(tracer.start_trace(name="x", session_id=None, metadata={})) is None
    assert asyncio.run(tracer.start_span(trace_id=None, name="x", metadata={})) is None
    asyncio.run(tracer.end_span(span_id=None, status="ok", metadata={}))
    asyncio.run(tracer.end_trace(trace_id=None, metadata={}))
    asyncio.run(tracer.shutdown())


def test_failing_tracer_is_fail_open() -> None:
    failing = FailingTracer()
    client = _client(SafeTracer(failing))
    started = time.perf_counter()
    completion = asyncio.run(
        client.complete(role="extraction", system=SYSTEM, user=USER, prompt_version="p.v1")
    )
    elapsed = time.perf_counter() - started
    assert completion.content == "ok"
    assert completion.trace_id is None  # span не открылся — id остаётся None
    assert failing.calls >= 1  # start_span пытался; end_span не звали — span не открылся
    assert elapsed < 5.0


def test_hanging_tracer_is_cut_by_timeout() -> None:
    client = _client(SafeTracer(HangingTracer()))
    started = time.perf_counter()
    completion = asyncio.run(
        client.complete(role="extraction", system=SYSTEM, user=USER, prompt_version="p.v1")
    )
    elapsed = time.perf_counter() - started
    assert completion.content == "ok"
    assert elapsed < 5.0  # 2 события × 2 с таймаут, без 10-секундного зависания


def test_strict_metadata_has_no_user_or_content() -> None:
    recorder = RecordingTracer()
    client = _client(recorder)
    completion = asyncio.run(
        client.complete(role="extraction", system=SYSTEM, user=USER, prompt_version="p.v1")
    )
    assert completion.trace_id is not None
    span_events = [payload for kind, payload in recorder.events if kind == "start_span"]
    end_events = [payload for kind, payload in recorder.events if kind == "end_span"]
    forbidden = {"user_id", "input", "output", "content", "prompt", "system"}
    for payload in span_events + end_events:
        keys = {key for key in payload if not key.startswith("_")}
        assert not keys & forbidden, keys
    end = end_events[-1]
    assert end["provider"] == "mock"
    assert end["model"] == MODEL
    assert end["prompt_version"] == "p.v1"
    assert end["status"] == "ok"
    assert "input_masked" not in end and "output_masked" not in end  # без DEBUG_CONTENT


def test_debug_content_is_masked() -> None:
    recorder = RecordingTracer()
    client = _client(recorder, llm_debug_content=True)
    asyncio.run(client.complete(role="extraction", system=SYSTEM, user=USER, prompt_version="p.v1"))
    end_events = [payload for kind, payload in recorder.events if kind == "end_span"]
    end = end_events[-1]
    assert "[EMAIL]" in end["input_masked"]
    assert "dev@example.com" not in end["input_masked"]
    assert len(end["input_masked"]) <= 2000


def test_mask_content_truncates() -> None:
    masked = mask_content("x" * 5000)
    assert len(masked) <= 2000


def test_trace_id_reaches_completion() -> None:
    recorder = RecordingTracer()
    client = _client(recorder)
    completion = asyncio.run(
        client.complete(
            role="extraction", system=SYSTEM, user=USER, prompt_version="p.v1", trace_id="trace-7"
        )
    )
    assert completion.trace_id == "trace-7"
    span_events = [payload for kind, payload in recorder.events if kind == "start_span"]
    assert span_events[-1]["_trace"] == "trace-7"


def test_half_configured_keys_fail_fast() -> None:
    with pytest.raises(ValueError, match="must be set together"):
        _settings(langfuse_public_key="pk-lf-test")


def test_build_tracer_without_keys_is_null() -> None:
    tracer = build_tracer(_settings())
    assert isinstance(tracer, NullTracer)


def test_safe_tracer_without_inner_is_noop() -> None:
    tracer = SafeTracer(None)
    assert asyncio.run(tracer.start_trace(name="x", session_id=None, metadata={})) is None
    asyncio.run(tracer.shutdown())
