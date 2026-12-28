"""Мок-кассеты, вычисляемые теми же функциями, что строят промпт (K-8).

Ключ кассеты = MockProvider.cassette_key(system=load_prompt(...).system,
user=build_user_prompt(chunk), response_schema=FactsExtraction, model) — правка
формата промпта/промпта меняет ключи, и тесты падают громко, а не «зелено мимо».
"""

import asyncio
import json
from typing import Any

from app.core.config import Settings
from app.llm.client import LLMClient
from app.llm.prompt_loader import EXTRACTION_PROMPT_NAME, load_prompt
from app.llm.providers.mock import MockProvider
from app.llm.schemas import FactsExtraction
from app.modules.resume_intelligence.analyzer.chunks import plan_chunks
from app.modules.resume_intelligence.analyzer.pipeline import build_user_prompt
from app.modules.resume_intelligence.parser.runner import parse_resume_bytes

__all__ = ["MODEL", "build_cassettes", "cassette_client", "empty_cassette_client"]

MODEL = "mock-extractor-v1"
_EMPTY_ANSWER = json.dumps({"facts": []})


def build_cassettes(
    data: bytes, answers_by_section: dict[str, str] | None = None
) -> dict[str, str]:
    """Кассеты на каждый чанк фикстуры; секция без ответа -> {"facts": []} (parsed без фактов)."""
    parsed = asyncio.run(parse_resume_bytes(data))
    prompt = load_prompt(EXTRACTION_PROMPT_NAME)
    answers = answers_by_section or {}
    cassettes: dict[str, str] = {}
    for chunk in plan_chunks([(section.name, section.text) for section in parsed.sections]):
        key = MockProvider.cassette_key(
            system=prompt.system,
            user=build_user_prompt(chunk),  # та же функция, что в пайплайне (K-8)
            response_schema=FactsExtraction,
            model=MODEL,
        )
        cassettes[key] = answers.get(chunk.section, _EMPTY_ANSWER)
    return cassettes


def cassette_client(
    pg: dict[str, str],
    *,
    data: bytes,
    answers_by_section: dict[str, str] | None = None,
    empty_for: list[bytes] | None = None,
    **settings_overrides: Any,
) -> LLMClient:
    """LLMClient на Mock-кассетах конкретной фикстуры (тот же путь, что в проде).

    empty_for — дополнительные фикстуры (второе резюме в merge-тестах): для их чанков
    выдаются пустые ответы, НО ключи, совпавшие с основным файлом, не перезаписываются.
    """
    cassettes = build_cassettes(data, answers_by_section)
    for extra_data in empty_for or []:
        for key, answer in build_cassettes(extra_data).items():
            cassettes.setdefault(key, answer)
    settings = Settings(
        _env_file=None,
        database_url=pg["app"],
        redis_url="redis://localhost:6379/0",
        jwt_secret="integration-test-jwt-secret-0123456789abcdef",
        ratelimit_hmac_key="integration-test-hmac-key-0123456789abcdef",
        llm_roles__extraction=f"mock:{MODEL}",
        **settings_overrides,
    )
    return LLMClient(settings, {"mock": MockProvider(cassettes=cassettes)})


def empty_cassette_client(pg: dict[str, str], data: bytes) -> LLMClient:
    """Клиент с пустыми ответами на все секции: резюме разбирается, фактов нет."""
    return cassette_client(pg, data=data)


def multi_cassette_client(pg: dict[str, str], datas: list[bytes]) -> LLMClient:
    """Клиент с пустыми кассетами для НЕСКОЛЬКИХ фикстур (пагинация и т.п.)."""
    cassettes: dict[str, str] = {}
    for data in datas:
        cassettes.update(build_cassettes(data))
    return _client(pg, MockProvider(cassettes=cassettes))


def no_cassette_client(pg: dict[str, str]) -> LLMClient:
    """Клиент вообще без кассет: любой вызов → ProviderError → extraction_failed."""
    return _client(pg, MockProvider())


def _client(pg: dict[str, str], provider: MockProvider) -> LLMClient:
    settings = Settings(
        _env_file=None,
        database_url=pg["app"],
        redis_url="redis://localhost:6379/0",
        jwt_secret="integration-test-jwt-secret-0123456789abcdef",
        ratelimit_hmac_key="integration-test-hmac-key-0123456789abcdef",
        llm_roles__extraction=f"mock:{MODEL}",
    )
    return LLMClient(settings, {"mock": provider})
