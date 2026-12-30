"""LLMClient: routing роль→цепочка провайдеров, fallback, retry structured output.

Контракт AI_DESIGN §2 (complete без embed — Q-7, Stage 4). Retry×1 при
невалидном JSON/schema с diagnostic-сообщением; исчерпание цепочки →
LLMError (наследник ExternalServiceError, ARCHITECTURE §7.1) со следом попыток.
"""

import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Protocol

from pydantic import BaseModel, ValidationError

from app.core.config import Settings
from app.llm.errors import LLMAttempt, LLMError
from app.llm.masking import MaskingPolicy
from app.llm.providers.base import Provider, ProviderError, Usage
from app.llm.providers.mock import MockProvider, mock_cost_usd
from app.llm.tracing import Tracer, mask_content

__all__ = ["Completion", "LLMClient", "build_llm_client"]

_VALID_ROLES = frozenset({"extraction", "evaluation"})


@dataclass(frozen=True)
class Completion:
    content: str
    parsed: BaseModel | None
    usage: Usage
    cost_usd: Decimal
    provider: str
    model: str
    fallbacks: list[str] = field(default_factory=list)
    trace_id: str | None = None
    latency_ms: int = 0


def _latency_ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)


def _parse_schema(content: str, schema: type[BaseModel]) -> BaseModel:
    """json-разбор + Pydantic-валидация (без retry — см. client)."""
    import json

    try:
        data = json.loads(content)
    except json.JSONDecodeError as exc:
        msg = f"invalid JSON from LLM: {exc.msg} at pos {exc.pos}"
        raise ValueError(msg) from exc
    return schema.model_validate(data)


class _ClientProtocol(Protocol):
    async def complete(
        self,
        *,
        role: str,
        system: str,
        user: str,
        response_schema: type[BaseModel] | None = None,
        masking: MaskingPolicy = MaskingPolicy.STRICT,
        prompt_version: str | None = None,
        trace_id: str | None = None,
    ) -> Completion: ...


class LLMClient:
    """Роли задач → цепочки provider:model из Settings (S2.0: роль extraction).

    tracer (S2.6) необязателен и fail-open: без него поведение прежнее (trace_id=None).
    """

    def __init__(
        self, settings: Settings, providers: dict[str, Provider], tracer: Tracer | None = None
    ) -> None:
        self._settings = settings
        self._providers = providers
        self._tracer = tracer
        self._role_chains: dict[str, list[tuple[str, str]]] = {
            "extraction": self._parse_chain(settings.llm_roles__extraction),
        }

    def _parse_chain(self, chain: str) -> list[tuple[str, str]]:
        result: list[tuple[str, str]] = []
        for entry in chain.split(","):
            provider_name, _, model = entry.strip().partition(":")
            if provider_name not in self._providers:
                msg = f"LLM provider {provider_name!r} is not registered"
                raise ValueError(msg)
            result.append((provider_name, model))
        return result

    async def complete(
        self,
        *,
        role: str,
        system: str,
        user: str,
        response_schema: type[BaseModel] | None = None,
        masking: MaskingPolicy = MaskingPolicy.STRICT,
        prompt_version: str | None = None,
        trace_id: str | None = None,
    ) -> Completion:
        if role not in _VALID_ROLES:
            msg = f"unknown LLM role {role!r}; valid: {sorted(_VALID_ROLES)}"
            raise ValueError(msg)
        chain = self._role_chains[role]
        _ = masking  # политика фиксируется контрактом; STRICT по умолчанию (AI_DESIGN §9)
        span_id = await self._start_span(role, trace_id)
        errors: list[str] = []
        attempts: list[LLMAttempt] = []
        attempted: list[str] = []
        try:
            for provider_name, model in chain:
                provider = self._providers[provider_name]
                prompt_user = user
                for attempt_number in (1, 2):  # retry×1 только на невалидный JSON/schema
                    started = time.perf_counter()
                    try:
                        response = await provider.complete(
                            system=system,
                            user=prompt_user,
                            response_schema=response_schema,
                            model=model,
                        )
                    except ProviderError as exc:
                        attempts.append(
                            LLMAttempt(
                                provider=provider_name,
                                model=model,
                                latency_ms=_latency_ms(started),
                                error=str(exc),
                            )
                        )
                        errors.append(f"{provider_name}: {exc}")
                        break  # сбой провайдера → следующий в цепочке
                    parsed: BaseModel | None = None
                    if response_schema is not None:
                        try:
                            parsed = _parse_schema(response.content, response_schema)
                        except (ValueError, ValidationError) as exc:
                            attempts.append(
                                LLMAttempt(
                                    provider=provider_name,
                                    model=model,
                                    latency_ms=_latency_ms(started),
                                    error=f"invalid response: {exc}",
                                )
                            )
                            errors.append(f"{provider_name}: attempt{attempt_number}: {exc}")
                            if attempt_number == 1:
                                # diagnostic-retry (AI_DESIGN §2): вторая попытка знает свою ошибку
                                prompt_user = (
                                    f"{user}\n\nYour previous reply was invalid: {exc}. "
                                    "Return ONLY valid JSON matching the schema."
                                )
                                continue
                            break  # второй провал → следующий провайдер
                    latency_ms = _latency_ms(started)
                    attempted.append(provider_name)
                    completion_trace_id = trace_id or span_id
                    await self._end_span(
                        span_id,
                        status="ok",
                        metadata=self._span_metadata(
                            role=role,
                            provider=provider_name,
                            model=model,
                            prompt_version=prompt_version,
                            tokens_in=response.usage.tokens_in,
                            tokens_out=response.usage.tokens_out,
                            cost_usd=mock_cost_usd(model, response.usage),
                            latency_ms=latency_ms,
                            status="ok",
                            fallbacks=attempted[1:],
                            input_text=user,
                            output_text=response.content,
                        ),
                    )
                    return Completion(
                        content=response.content,
                        parsed=parsed,
                        usage=response.usage,
                        cost_usd=mock_cost_usd(model, response.usage),
                        provider=provider_name,
                        model=model,
                        fallbacks=attempted[1:],
                        trace_id=completion_trace_id,
                        latency_ms=latency_ms,
                    )
            msg = f"all providers failed for role {role!r}: {'; '.join(errors)}"
            raise LLMError(msg, attempts=attempts) from None
        except LLMError as exc:
            await self._end_span(
                span_id,
                status="error",
                metadata=self._span_metadata(
                    role=role,
                    provider=exc.last_provider,
                    model=exc.last_model,
                    prompt_version=prompt_version,
                    tokens_in=0,
                    tokens_out=0,
                    cost_usd=None,
                    latency_ms=sum(attempt.latency_ms for attempt in exc.attempts),
                    status="error",
                    fallbacks=[],
                    input_text=None,
                    output_text=None,
                ),
            )
            raise

    async def _start_span(self, role: str, trace_id: str | None) -> str | None:
        if self._tracer is None:
            return None
        return await self._tracer.start_span(
            trace_id=trace_id, name=f"llm.{role}", metadata={"role": role}
        )

    def _span_metadata(
        self,
        *,
        role: str,
        provider: str | None,
        model: str | None,
        prompt_version: str | None,
        tokens_in: int,
        tokens_out: int,
        cost_usd: Decimal | None,
        latency_ms: int,
        status: str,
        fallbacks: list[str],
        input_text: str | None,
        output_text: str | None,
    ) -> dict[str, Any]:
        """STRICT-метаданные (AI_DESIGN §9): без user_id и без сырых текстов."""
        metadata: dict[str, Any] = {
            "role": role,
            "provider": provider,
            "model": model,
            "prompt_version": prompt_version,
            "tokens_in": tokens_in,
            "tokens_out": tokens_out,
            "cost_usd": None if cost_usd is None else str(cost_usd),
            "latency_ms": latency_ms,
            "status": status,
            "fallbacks": fallbacks,
        }
        if self._settings.llm_debug_content and input_text is not None:
            metadata["input_masked"] = mask_content(input_text)
        if self._settings.llm_debug_content and output_text is not None:
            metadata["output_masked"] = mask_content(output_text)
        return metadata

    async def _end_span(
        self, span_id: str | None, *, status: str, metadata: dict[str, Any]
    ) -> None:
        if self._tracer is None or span_id is None:
            return
        await self._tracer.end_span(span_id=span_id, status=status, metadata=metadata)


def build_llm_client(
    settings: Settings,
    *,
    extra_providers: Mapping[str, Provider] | None = None,
    tracer: Tracer | None = None,
) -> LLMClient:
    """Фабрика клиента; extra_providers — провайдеры модулей (heuristic, S2.4c).

    app/llm остаётся независимым от модулей (X1 R2): своих провайдеров модули
    регистрирует composition root (main.py).
    """
    providers: dict[str, Provider] = {MockProvider.name: MockProvider()}
    if extra_providers:
        providers.update(extra_providers)
    return LLMClient(settings, providers, tracer=tracer)
