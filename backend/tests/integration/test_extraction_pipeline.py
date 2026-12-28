"""S2.4b integration: extraction pipeline на Mock-кассетах (реальная PG, FakeStorage).

Кассеты вычисляются теми же функциями, что строят промпт (K-8):
tests/helpers/cassettes.build_cassettes. TestClient выполняет background-задачу
до возврата из post() — статус после POST уже финальный.
"""

import asyncio
import json
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.db import create_db_engine
from app.llm.providers.mock import MockProvider
from app.modules.resume_intelligence.pipeline import mark_interrupted_resumes_failed
from tests.conftest import _truncate, fetch_all, run_write
from tests.helpers.auth import auth, seed_user
from tests.helpers.cassettes import (
    MODEL,
    build_cassettes,
    cassette_client,
    no_cassette_client,
)
from tests.helpers.files import make_pdf

RESUME = make_pdf(
    [
        "Alex Engineer",
        "Experience",
        "Senior Python Developer at Acme Corp (2021 - 2024)",
        "Skills",
        "Python, FastAPI, Docker",
        "Education",
        "BSc, State University (2015 - 2019)",
    ]
)
# Тот же блок навыков (та же секция -> те же кассеты), другой header/checksum.
RESUME_SECOND = make_pdf(
    [
        "Alex Engineer (updated)",
        "Skills",
        "Python, FastAPI, Docker",
    ]
)

SKILLS_ANSWER = json.dumps(
    {
        "facts": [
            {
                "type": "skill",
                "payload": {"skill": "Python"},
                "quote": "Python, FastAPI, Docker",
                "confidence": 0.9,
            },
            {
                "type": "skill",
                "payload": {"skill": "FastAPI"},
                "quote": "Python, FastAPI, Docker",
                "confidence": 0.9,
            },
            # выдуманная цитата (в тексте резюме её нет) -> no_quote
            {
                "type": "skill",
                "payload": {"skill": "TensorFlow"},
                "quote": "Deep TensorFlow practice everywhere",
                "confidence": 0.9,
            },
            # confidence ниже порога -> low_confidence
            {
                "type": "skill",
                "payload": {"skill": "Docker"},
                "quote": "Python, FastAPI, Docker",
                "confidence": 0.3,
            },
            # дубль skill:python внутри пачки -> duplicate
            {
                "type": "skill",
                "payload": {"skill": "Python"},
                "quote": "Python, FastAPI, Docker",
                "confidence": 0.9,
            },
        ]
    }
)
EXPERIENCE_ANSWER = json.dumps(
    {
        "facts": [
            {
                "type": "experience",
                "payload": {
                    "company": "Acme Corp",
                    "title": "Senior Python Developer",
                    "start": "2021-03",
                    "end": "2024-06",
                },
                "quote": "Senior Python Developer at Acme Corp (2021 - 2024)",
                "confidence": 0.85,
            }
        ]
    }
)


@pytest.fixture(autouse=True)
def _clean(pg: dict[str, str]) -> Iterator[None]:
    asyncio.run(_truncate(pg["admin"]))
    yield
    asyncio.run(_truncate(pg["admin"]))


@contextmanager
def extraction_app(make: Any, llm_client: Any) -> Iterator[tuple[TestClient, Any]]:
    client, storage = make(llm_client=llm_client)
    with client:
        yield client, storage


def _facts_client(pg: dict[str, str], *, with_second_resume: bool = False) -> Any:
    return cassette_client(
        pg,
        data=RESUME,
        answers_by_section={"skills": SKILLS_ANSWER, "experience": EXPERIENCE_ANSWER},
        empty_for=[RESUME_SECOND] if with_second_resume else None,
    )


def _upload(
    client: TestClient, user_id: uuid.UUID, data: bytes = RESUME, name: str = "cv.pdf"
) -> Any:
    return client.post(
        "/api/v1/resumes", headers=auth(user_id), files={"resume": (name, data, "application/pdf")}
    )


def _resume_row(pg: dict[str, str]) -> dict[str, Any]:
    rows = fetch_all(pg["admin"], "SELECT id, career_profile_id, status FROM resumes")
    assert len(rows) == 1
    return dict(rows[0])


def test_pipeline_creates_only_grounded_drafts(app_client_factory: Any, pg: dict[str, str]) -> None:
    with extraction_app(app_client_factory, _facts_client(pg)) as (client, _storage):
        user_id = seed_user(pg, "ext@example.com")
        response = _upload(client, user_id)
        assert response.status_code == 202, response.text
        detail = client.get(
            f"/api/v1/resumes/{response.json()['id']}", headers=auth(user_id)
        ).json()
    assert detail["status"] == "parsed"
    assert detail["factsSummary"]["total"] == 3
    facts = fetch_all(
        pg["admin"],
        "SELECT fact_type, payload, evidence, confidence FROM profile_facts ORDER BY fact_type",
    )
    assert sorted(row["fact_type"] for row in facts) == ["experience", "skill", "skill"]
    skills = {row["payload"]["skill"] for row in facts if row["fact_type"] == "skill"}
    assert skills == {"Python", "FastAPI"}
    for row in facts:
        assert row["evidence"], "CHECK-evidence: ни одного LLM-факта без цитаты"
        assert len(row["evidence"]) == 1
        item = row["evidence"][0]
        assert item["resume_id"] == str(_resume_row(pg)["id"])
        assert item["section"] in {"skills", "experience"}


def test_llm_fact_without_valid_quote_never_persists(
    app_client_factory: Any, pg: dict[str, str]
) -> None:
    with extraction_app(app_client_factory, _facts_client(pg)) as (client, _storage):
        user_id = seed_user(pg, "inv@example.com")
        _upload(client, user_id)
    rows = fetch_all(
        pg["admin"],
        "SELECT 1 FROM profile_facts WHERE source='llm_extraction' "
        "AND jsonb_array_length(evidence)=0",
    )
    assert rows == []


def test_ai_invocations_recorded(app_client_factory: Any, pg: dict[str, str]) -> None:
    with extraction_app(app_client_factory, _facts_client(pg)) as (client, _storage):
        user_id = seed_user(pg, "ai@example.com")
        _upload(client, user_id)
    rows = fetch_all(
        pg["admin"],
        "SELECT purpose, provider, model, prompt_version, tokens_in, status "
        "FROM ai_invocations ORDER BY created_at, id",
    )
    # по одной строке на чанк: header, experience, skills, education
    assert len(rows) == 4
    for row in rows:
        assert row["purpose"] == "resume_parse"
        assert row["provider"] == "mock"
        assert row["model"] == MODEL
        assert row["prompt_version"] == "resume_extraction.v1"
        assert row["tokens_in"] > 0
        assert row["status"] == "ok"


def test_audit_has_rejection_counts(app_client_factory: Any, pg: dict[str, str]) -> None:
    with extraction_app(app_client_factory, _facts_client(pg)) as (client, _storage):
        user_id = seed_user(pg, "aud@example.com")
        _upload(client, user_id)
    rows = fetch_all(pg["admin"], "SELECT context FROM audit_events WHERE action='resume.parsed'")
    assert len(rows) == 1
    context = rows[0]["context"]
    assert context["rejected"] == {"no_quote": 1, "low_confidence": 1, "duplicate": 1}
    assert context["drafts"] == 3


def test_reparse_keeps_confirmed_and_supersedes_drafts(
    app_client_factory: Any, pg: dict[str, str]
) -> None:
    with extraction_app(app_client_factory, _facts_client(pg)) as (client, _storage):
        user_id = seed_user(pg, "rp@example.com")
        resume_id = uuid.UUID(_upload(client, user_id).json()["id"])
        # «подтверждаем» python-факт напрямую (API подтверждения — S2.5a)
        run_write(
            pg["admin"],
            "UPDATE profile_facts SET status='confirmed', verified=true, verified_at=now() "
            "WHERE fact_type='skill' AND payload->>'skill_id'='python'",
        )
        confirmed_before = fetch_all(
            pg["admin"],
            "SELECT id, payload, evidence, verified_at FROM profile_facts WHERE status='confirmed'",
        )
        assert len(confirmed_before) == 1
        reparse = client.post(f"/api/v1/resumes/{resume_id}/reparse", headers=auth(user_id))
        assert reparse.status_code == 202, reparse.text
    counts = {
        row["status"]: row["count"]
        for row in fetch_all(
            pg["admin"], "SELECT status, count(*) AS count FROM profile_facts GROUP BY status"
        )
    }
    # confirmed python не supersede'ится (только draft), его ключ совпал с новым ->
    # новый draft не создан; superseded: старые fastapi/experience; новые draft: те же два
    assert counts == {"confirmed": 1, "superseded": 2, "draft": 2}
    confirmed_after = fetch_all(
        pg["admin"],
        "SELECT id, payload, evidence, verified_at FROM profile_facts WHERE status='confirmed'",
    )
    assert confirmed_after == confirmed_before  # payload/verified_at не тронуты
    superseded_by = fetch_all(
        pg["admin"],
        "SELECT count(*) AS count FROM profile_facts "
        "WHERE status='superseded' AND superseded_by IS NOT NULL",
    )
    assert superseded_by[0]["count"] == 2  # python/fastapi получили замену, experience — нет


def test_merge_adds_evidence_to_confirmed(app_client_factory: Any, pg: dict[str, str]) -> None:
    client_llm = _facts_client(pg, with_second_resume=True)
    with extraction_app(app_client_factory, client_llm) as (client, _storage):
        user_id = seed_user(pg, "mg@example.com")
        _upload(client, user_id)
        run_write(
            pg["admin"],
            "UPDATE profile_facts SET status='confirmed', verified=true "
            "WHERE fact_type='skill' AND payload->>'skill_id'='python'",
        )
        # Второе резюме: та же секция skills -> те же кассеты; resume_id в evidence другой
        second = _upload(client, user_id, RESUME_SECOND, "cv2.pdf")
        assert second.status_code == 202, second.text
    python_rows = fetch_all(
        pg["admin"],
        "SELECT status, jsonb_array_length(evidence) AS evidence_count, resume_id "
        "FROM profile_facts WHERE payload->>'skill_id'='python'",
    )
    confirmed = [row for row in python_rows if row["status"] == "confirmed"]
    assert len(confirmed) == 1
    assert confirmed[0]["evidence_count"] == 2  # +1 evidence от второго резюме
    drafts = [row for row in python_rows if row["status"] == "draft"]
    assert drafts == []  # новый draft python не создан (ключ совпал с confirmed)


def test_llm_failure_marks_resume_failed(app_client_factory: Any, pg: dict[str, str]) -> None:
    with extraction_app(app_client_factory, no_cassette_client(pg)) as (client, _storage):
        user_id = seed_user(pg, "fail@example.com")
        response = _upload(client, user_id)
        assert response.status_code == 202
        detail = client.get(
            f"/api/v1/resumes/{response.json()['id']}", headers=auth(user_id)
        ).json()
    assert detail["status"] == "failed"
    assert detail["parseError"]["code"] == "extraction_failed"
    assert detail["parseError"]["retried"] is False
    assert fetch_all(pg["admin"], "SELECT 1 FROM profile_facts") == []
    invocations = fetch_all(
        pg["admin"], "SELECT provider, model, status, tokens_in FROM ai_invocations"
    )
    assert len(invocations) == 1
    assert invocations[0]["status"] == "error:external_service_error"
    assert invocations[0]["provider"] == "mock"
    assert invocations[0]["tokens_in"] == 0
    audit = fetch_all(pg["admin"], "SELECT context FROM audit_events WHERE action='resume.failed'")
    assert audit == [{"context": {"code": "extraction_failed"}}]


def test_watchdog_marks_interrupted_failed(app_client_factory: Any, pg: dict[str, str]) -> None:
    with extraction_app(app_client_factory, _facts_client(pg)) as (client, _storage):
        user_id = seed_user(pg, "wd@example.com")
        _upload(client, user_id)
    run_write(pg["admin"], "UPDATE resumes SET status='parsing'")
    engine = create_db_engine(pg["app"])
    try:
        count = asyncio.run(
            mark_interrupted_resumes_failed(async_sessionmaker(engine, expire_on_commit=False))
        )
    finally:
        asyncio.run(engine.dispose())
    assert count == 1
    row = fetch_all(pg["admin"], "SELECT status, parse_error FROM resumes")[0]
    assert row["status"] == "failed"
    assert row["parse_error"]["code"] == "interrupted"


def test_empty_cassette_parses_without_facts(app_client_factory: Any, pg: dict[str, str]) -> None:
    """Пустые кассеты ({"facts": []}) — parsed, ноль фактов, invocations записаны."""
    with extraction_app(app_client_factory, cassette_client(pg, data=RESUME)) as (
        client,
        _storage,
    ):
        user_id = seed_user(pg, "empty@example.com")
        response = _upload(client, user_id)
        detail = client.get(
            f"/api/v1/resumes/{response.json()['id']}", headers=auth(user_id)
        ).json()
    assert detail["status"] == "parsed"
    assert detail["factsSummary"]["total"] == 0
    assert len(fetch_all(pg["admin"], "SELECT 1 FROM profile_facts")) == 0
    assert len(fetch_all(pg["admin"], "SELECT 1 FROM ai_invocations")) == 4


def test_build_cassettes_uses_pipeline_prompt_builder(pg: dict[str, str]) -> None:
    """K-8: ключи кассет из хелпера совпадают с ключами реального вызова (см. тесты выше)."""
    cassettes = build_cassettes(RESUME)
    assert len(cassettes) == 4  # header, experience, skills, education
    assert all(answer == '{"facts": []}' for answer in cassettes.values())
    assert MockProvider(cassettes=cassettes)._cassettes == cassettes
