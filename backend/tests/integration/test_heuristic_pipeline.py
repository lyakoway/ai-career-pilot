"""S2.4c integration: heuristic-провайдер сквозь реальный пайплайн (PG, FakeStorage).

UJ-1 без LLM-ключей: role=heuristic:heuristic-v1 — upload → parsed → draft-факты
с цитатами; контракт mock («нет кассеты → ошибка») не меняется.
"""

import asyncio
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.llm.client import LLMClient
from app.llm.providers.mock import MockProvider
from app.modules.resume_intelligence.analyzer.evidence import find_quote
from app.modules.resume_intelligence.analyzer.heuristic import HeuristicProvider
from app.modules.resume_intelligence.analyzer.skills import SkillCatalog
from app.modules.resume_intelligence.parser.runner import parse_resume_bytes
from tests.conftest import _truncate, fetch_all
from tests.helpers.auth import auth, seed_user, test_settings
from tests.helpers.files import make_pdf

RESUME = make_pdf(
    [
        "Alex Engineer",
        "Experience",
        "Senior Python Developer at Acme Corp (2021 - 2024)",
        "Skills",
        "Python, FastAPI, Docker, Kubernetes",
    ]
)


@pytest.fixture(autouse=True)
def _clean(pg: dict[str, str]) -> Iterator[None]:
    asyncio.run(_truncate(pg["admin"]))
    yield
    asyncio.run(_truncate(pg["admin"]))


@contextmanager
def heuristic_app(make: Any, pg: dict[str, str]) -> Iterator[tuple[TestClient, Any]]:
    settings = test_settings(pg, llm_roles__extraction="heuristic:heuristic-v1")
    client_llm = LLMClient(
        settings,
        {
            "mock": MockProvider(),
            "heuristic": HeuristicProvider(catalog=SkillCatalog.default()),
        },
    )
    client, storage = make(llm_client=client_llm, llm_roles__extraction="heuristic:heuristic-v1")
    with client:
        yield client, storage


def _upload(client: TestClient, user_id: uuid.UUID) -> Any:
    return client.post(
        "/api/v1/resumes",
        headers=auth(user_id),
        files={"resume": ("cv.pdf", RESUME, "application/pdf")},
    )


def test_heuristic_pipeline_creates_grounded_drafts(
    app_client_factory: Any, pg: dict[str, str]
) -> None:
    with heuristic_app(app_client_factory, pg) as (client, _storage):
        user_id = seed_user(pg, "heu@example.com")
        response = _upload(client, user_id)
        assert response.status_code == 202, response.text
        detail = client.get(
            f"/api/v1/resumes/{response.json()['id']}", headers=auth(user_id)
        ).json()
    assert detail["status"] == "parsed"
    summary = detail["factsSummary"]
    assert summary["byType"]["skill"] >= 1
    assert summary["byType"]["experience"] >= 1
    facts = fetch_all(pg["admin"], "SELECT fact_type, payload, evidence FROM profile_facts")
    full_text = asyncio.run(parse_resume_bytes(RESUME)).text
    for row in facts:
        assert row["evidence"], "цитата обязательна и для rule-based фактов"
        quote = row["evidence"][0]["quote"]
        assert find_quote(quote, full_text), quote
    experience = [row for row in facts if row["fact_type"] == "experience"]
    assert experience[0]["payload"]["company_norm"] == "acme"


def test_heuristic_facts_pass_evidence_invariant(
    app_client_factory: Any, pg: dict[str, str]
) -> None:
    with heuristic_app(app_client_factory, pg) as (client, _storage):
        user_id = seed_user(pg, "heu2@example.com")
        _upload(client, user_id)
    rows = fetch_all(
        pg["admin"],
        "SELECT 1 FROM profile_facts WHERE source='llm_extraction' "
        "AND jsonb_array_length(evidence)=0",
    )
    assert rows == []


def test_heuristic_invocations_recorded(app_client_factory: Any, pg: dict[str, str]) -> None:
    with heuristic_app(app_client_factory, pg) as (client, _storage):
        user_id = seed_user(pg, "heu3@example.com")
        _upload(client, user_id)
    rows = fetch_all(
        pg["admin"],
        "SELECT provider, model, tokens_in, tokens_out, cost_usd, status "
        "FROM ai_invocations ORDER BY created_at, id",
    )
    assert len(rows) >= 3  # header, experience, skills
    assert {row["provider"] for row in rows} == {"heuristic"}
    assert {row["model"] for row in rows} == {"heuristic-v1"}
    for row in rows:
        assert row["tokens_in"] == 0 and row["tokens_out"] == 0
        assert row["cost_usd"] == 0  # Decimal('0.000000')
        assert row["status"] == "ok"


def test_heuristic_wired_by_default_app() -> None:
    """_module_providers: роль heuristic -> провайдер регистрируется; mock -> нет."""
    from app.main import _module_providers

    def settings(role: str) -> Any:
        return test_settings({"app": "postgresql+asyncpg://x@l/x"}, llm_roles__extraction=role)

    heuristic = _module_providers(settings("heuristic:heuristic-v1"))
    assert list(heuristic) == ["heuristic"]
    assert heuristic["heuristic"].name == "heuristic"
    assert _module_providers(settings("mock:mock-extractor-v1")) == {}
    assert _module_providers(settings("mock:mock-extractor-v1,heuristic:heuristic-v1")) != {}


def test_mock_without_cassette_still_fails(app_client_factory: Any, pg: dict[str, str]) -> None:
    """Контракт mock не изменился: клиент без кассет → extraction_failed."""
    settings = test_settings(pg)
    client_llm = LLMClient(settings, {"mock": MockProvider()})
    client, _storage = app_client_factory(llm_client=client_llm)
    with client:
        user_id = seed_user(pg, "mock@example.com")
        response = client.post(
            "/api/v1/resumes",
            headers=auth(user_id),
            files={"resume": ("cv.pdf", RESUME, "application/pdf")},
        )
        assert response.status_code == 202
        detail = client.get(
            f"/api/v1/resumes/{response.json()['id']}", headers=auth(user_id)
        ).json()
    assert detail["status"] == "failed"
    assert detail["parseError"]["code"] == "extraction_failed"


def test_default_app_registers_heuristic_by_role(
    app_client_factory: Any, pg: dict[str, str]
) -> None:
    """create_app без инжекции: роль heuristic -> реальный upload работает end-to-end."""
    client, _storage = app_client_factory(llm_roles__extraction="heuristic:heuristic-v1")
    with client:
        user_id = seed_user(pg, "auto@example.com")
        response = _upload(client, user_id)
        detail = client.get(
            f"/api/v1/resumes/{response.json()['id']}", headers=auth(user_id)
        ).json()
    assert detail["status"] == "parsed"
    assert detail["factsSummary"]["byType"]["experience"] >= 1
    assert uuid.UUID(response.json()["id"])  # форма ответа консистентна
