"""Ошибка LLM-вызова после исчерпания цепочки провайдеров (ARCHITECTURE §7.1).

attempts — диагностический след всех попыток (provider/model/latency/краткая ошибка):
попадает в ai_invocations и логи, но не содержит контент промпта (PII-редакция).
"""

from dataclasses import dataclass

from app.core.errors import ExternalServiceError

__all__ = ["LLMAttempt", "LLMError"]


@dataclass(frozen=True)
class LLMAttempt:
    provider: str
    model: str
    latency_ms: int
    error: str


class LLMError(ExternalServiceError):
    """Все провайдеры цепочки не дали валидного ответа; attempts — для ai_invocations/логов."""

    def __init__(self, message: str, *, attempts: list[LLMAttempt]) -> None:
        super().__init__(message)
        self.attempts = attempts
        self.last_provider = attempts[-1].provider if attempts else None
        self.last_model = attempts[-1].model if attempts else None
