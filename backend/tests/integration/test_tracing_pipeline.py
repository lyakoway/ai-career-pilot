"""S2.6 integration: trace_id из корневого трейса доходит до ai_invocations (fail-open)."""

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest

from app.llm.client import LLMClient
from app.llm.providers.mock import MockProvider
from tests.conftest import _truncate, fetch_all
from tests.helpers.auth import auth, seed_user
from tests.helpers.cassettes import MODEL, build_cassettes
from tests.helpers.files import make_pdf
from tests.unit.test_tracing import RecordingTracer

RESUME = make_pdf(["Alex Developer", "Skills", "Python, FastAPI"])


@pytest.fixture(autouse=True)
def _clean(pg: dict[str, str]) -> Iterator[None]:
    asyncio.run(_truncate(pg["admin"]))
    yield
    asyncio.run(_truncate(pg["admin"]))


def test_trace_id_reaches_invocations(app_client_factory: Any, pg: dict[str, str]) -> None:
    recorder = RecordingTracer()
    client_llm = LLMClient(
        # роль mock + кассеты на все секции фикстуры; tracer у клиента и у пайплайна общий
        __import__("app.core.config", fromlist=["Settings"]).Settings(
            _env_file=None,
            database_url=pg["app"],
            redis_url="redis://localhost:6379/0",
            jwt_secret="integration-test-jwt-secret-0123456789abcdef",
            ratelimit_hmac_key="integration-test-hmac-key-0123456789abcdef",
            llm_roles__extraction=f"mock:{MODEL}",
        ),
        {"mock": MockProvider(cassettes=build_cassettes(RESUME))},
        tracer=recorder,
    )
    client, _storage = app_client_factory(
        llm_client=client_llm, llm_roles__extraction=f"mock:{MODEL}", tracer=recorder
    )
    with client:
        user_id = seed_user(pg, "trace@example.com")
        response = client.post(
            "/api/v1/resumes",
            headers=auth(user_id),
            files={"resume": ("cv.pdf", RESUME, "application/pdf")},
        )
        assert response.status_code == 202, response.text
        detail = client.get(
            f"/api/v1/resumes/{response.json()['id']}", headers=auth(user_id)
        ).json()
    assert detail["status"] == "parsed"
    invocations = fetch_all(pg["admin"], "SELECT trace_id FROM ai_invocations")
    assert invocations
    assert {row["trace_id"] for row in invocations} == {"trace-1"}
    # корневой трейс закрыт с финальным статусом
    end_events = [payload for kind, payload in recorder.events if kind == "end_trace"]
    assert end_events and end_events[-1]["_id"] == "trace-1"
    assert end_events[-1]["status"] == "parsed"
