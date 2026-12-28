"""S2.3b integration: /api/v1/resumes — реальная PG (роль cp_app), FakeStorage, subprocess-парсер.

Background-пайплайн при TestClient выполняется ДО возврата ответа — после POST
статус резюме уже финальный (docs/plan/README.md §10), sleep не нужен.
"""

import asyncio
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.storage_errors import StorageUnavailableError
from tests.conftest import _truncate, fetch_all, run_write
from tests.helpers.auth import auth, seed_fact, seed_user
from tests.helpers.cassettes import empty_cassette_client, multi_cassette_client
from tests.helpers.files import make_docx, make_pdf, make_zip

PDF = make_pdf(
    [
        "Alex Engineer",
        "Experience",
        "Senior Python Developer at Acme Corp (2021 - 2024)",
        "Skills",
        "Python, FastAPI, Docker",
    ]
)
DOCX = make_docx(
    [
        ("Иван Иванов", "Title"),
        ("Опыт работы", "Heading1"),
        ("Senior Frontend Developer @ Ромашка, март 2022 — настоящее время", None),
        ("Навыки", "Heading1"),
        ("TypeScript, React", None),
    ]
)
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_RESPONSE_KEYS = {
    "id",
    "status",
    "filename",
    "contentType",
    "sizeBytes",
    "language",
    "parseError",
    "createdAt",
    "updatedAt",
}
_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


@pytest.fixture(autouse=True)
def _clean(pg: dict[str, str]) -> Iterator[None]:
    asyncio.run(_truncate(pg["admin"]))
    yield
    asyncio.run(_truncate(pg["admin"]))


@contextmanager
def resume_app(make: Any, llm_client: Any = None) -> Iterator[tuple[TestClient, Any]]:
    """llm_client обязателен для тестов, где пайплайн доходит до extraction (S2.4b)."""
    client, storage = make(llm_client=llm_client)
    with client:
        yield client, storage


def _pdf_client(pg: dict[str, str]) -> Any:
    return empty_cassette_client(pg, PDF)


def _docx_client(pg: dict[str, str]) -> Any:
    return empty_cassette_client(pg, DOCX)


def _upload(
    client: TestClient,
    user_id: uuid.UUID,
    data: bytes = PDF,
    name: str = "cv.pdf",
    mime: str = "application/pdf",
) -> Any:
    return client.post(
        "/api/v1/resumes", headers=auth(user_id), files={"resume": (name, data, mime)}
    )


def _only_resume(pg: dict[str, str]) -> dict[str, Any]:
    rows = fetch_all(pg["admin"], "SELECT id, career_profile_id FROM resumes")
    assert len(rows) == 1
    return dict(rows[0])


def _audit_actions(pg: dict[str, str]) -> list[str]:
    rows = fetch_all(pg["admin"], "SELECT action FROM audit_events ORDER BY created_at, id")
    return [str(row["action"]) for row in rows]


def _fact_base(pg: dict[str, str], user_id: uuid.UUID, resume_id: uuid.UUID) -> dict[str, Any]:
    return {
        "user_id": user_id,
        "career_profile_id": _only_resume(pg)["career_profile_id"],
        "resume_id": resume_id,
    }


def test_upload_requires_auth(app_client_factory: Any) -> None:
    with resume_app(app_client_factory) as (client, _storage):
        response = client.post(
            "/api/v1/resumes", files={"resume": ("cv.pdf", PDF, "application/pdf")}
        )
    assert response.status_code == 401


def test_upload_pdf_runs_pipeline_and_persists(app_client_factory: Any, pg: dict[str, str]) -> None:
    with resume_app(app_client_factory, _pdf_client(pg)) as (client, storage):
        user_id = seed_user(pg, "a@example.com")
        response = _upload(client, user_id)
        assert response.status_code == 202, response.text
        body = response.json()
        assert set(body) == _RESPONSE_KEYS
        assert body["status"] == "parsing"  # ответ 202 формируется до background-задачи
        # TestClient выполняет background-задачу до возврата из post(): статус уже финальный
        final = client.get(f"/api/v1/resumes/{body['id']}", headers=auth(user_id)).json()
    assert final["status"] == "parsed"
    assert final["language"] == "en"
    assert final["parseError"] is None
    assert final["factsSummary"]["total"] == 0
    assert body["filename"] == "cv.pdf"
    assert body["contentType"] == "application/pdf"
    assert body["sizeBytes"] == len(PDF)

    # S3: ключ генерирует сервер — users/{uid}/resumes/{id}/{sanitized} (SECURITY §4)
    assert list(storage.objects) == [f"users/{user_id}/resumes/{body['id']}/cv.pdf"]
    # авто-Default профиль при первой загрузке (Q-1)
    profiles = fetch_all(pg["admin"], "SELECT name, is_active FROM career_profiles")
    assert profiles == [{"name": "Default", "is_active": False}]
    assert _audit_actions(pg) == ["resume.uploaded", "resume.parsed"]


def test_upload_docx_russian(app_client_factory: Any, pg: dict[str, str]) -> None:
    with resume_app(app_client_factory, _docx_client(pg)) as (client, _storage):
        user_id = seed_user(pg, "ru@example.com")
        response = _upload(client, user_id, DOCX, "resume.docx", DOCX_MIME)
        assert response.status_code == 202, response.text
        final = client.get(f"/api/v1/resumes/{response.json()['id']}", headers=auth(user_id)).json()
    assert final["status"] == "parsed"
    assert final["language"] == "ru"


def test_upload_magic_mismatch_rejected(app_client_factory: Any, pg: dict[str, str]) -> None:
    """PDF-байты, заявленные как DOCX → 422; ни S3-объекта, ни записи."""
    with resume_app(app_client_factory) as (client, storage):
        user_id = seed_user(pg, "m@example.com")
        response = _upload(client, user_id, PDF, "cv.docx", DOCX_MIME)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "upload_type_mismatch"
    assert storage.objects == {}
    assert fetch_all(pg["admin"], "SELECT 1 FROM resumes") == []


def test_upload_too_large_rejected(app_client_factory: Any, pg: dict[str, str]) -> None:
    oversized = b"%PDF-1.4" + b"x" * (16 * 1024 * 1024)
    with resume_app(app_client_factory) as (client, storage):
        user_id = seed_user(pg, "big@example.com")
        response = _upload(client, user_id, oversized)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "upload_too_large"
    assert storage.objects == {}


def test_upload_duplicate_returns_existing(app_client_factory: Any, pg: dict[str, str]) -> None:
    """Checksum-дедуп: повтор того же файла → 200 с существующей записью (STAGE_2_PLAN §6)."""
    with resume_app(app_client_factory, _pdf_client(pg)) as (client, storage):
        user_id = seed_user(pg, "d@example.com")
        first = _upload(client, user_id)
        second = _upload(client, user_id, PDF, "renamed.pdf")  # имя не влияет на дедуп
    assert first.status_code == 202
    assert second.status_code == 200
    assert second.json()["id"] == first.json()["id"]
    assert len(storage.objects) == 1
    assert len(fetch_all(pg["admin"], "SELECT 1 FROM resumes")) == 1
    assert _audit_actions(pg).count("resume.uploaded") == 1


def test_upload_zip_bomb_rejected(app_client_factory: Any, pg: dict[str, str]) -> None:
    document_xml = f'<w:document xmlns:w="{_W_NS}"/>'.encode()
    bomb = make_zip(
        {
            "[Content_Types].xml": b"<Types/>",
            "word/document.xml": document_xml,
            "word/media/bomb.bin": b"\0" * (4 * 1024 * 1024),
        }
    )
    with resume_app(app_client_factory) as (client, storage):
        user_id = seed_user(pg, "z@example.com")
        response = _upload(client, user_id, bomb, "bomb.docx", DOCX_MIME)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "upload_decompression_limit"
    assert storage.objects == {}


def test_storage_failure_returns_503_and_nothing_persisted(
    app_client_factory: Any, pg: dict[str, str]
) -> None:
    with resume_app(app_client_factory) as (client, storage):
        storage.fail_put = StorageUnavailableError("storage down")
        user_id = seed_user(pg, "s@example.com")
        response = _upload(client, user_id)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "external_service_error"
    assert fetch_all(pg["admin"], "SELECT 1 FROM resumes") == []


def test_tenant_isolation_matrix(app_client_factory: Any, pg: dict[str, str]) -> None:
    """Чужой id → 404 на каждом эндпоинте (SECURITY §3: не раскрываем существование)."""
    with resume_app(app_client_factory, _pdf_client(pg)) as (client, storage):
        owner = seed_user(pg, "owner@example.com")
        stranger = seed_user(pg, "stranger@example.com")
        resume_id = _upload(client, owner).json()["id"]
        headers = auth(stranger)
        results = {
            "get": client.get(f"/api/v1/resumes/{resume_id}", headers=headers).status_code,
            "file": client.get(f"/api/v1/resumes/{resume_id}/file", headers=headers).status_code,
            "delete": client.delete(f"/api/v1/resumes/{resume_id}", headers=headers).status_code,
            "reparse": client.post(
                f"/api/v1/resumes/{resume_id}/reparse", headers=headers
            ).status_code,
        }
        listing = client.get("/api/v1/resumes", headers=headers).json()
        invalid = client.get("/api/v1/resumes/not-a-uuid", headers=headers).status_code
    assert results == {"get": 404, "file": 404, "delete": 404, "reparse": 404}
    assert listing == {"items": [], "nextCursor": None}
    assert invalid == 422
    assert len(fetch_all(pg["admin"], "SELECT 1 FROM resumes")) == 1  # объект A не затронут
    assert storage.deleted == []


def test_list_resumes_keyset_pagination(app_client_factory: Any, pg: dict[str, str]) -> None:
    variants = [PDF] + [PDF.replace(b"Alex Engineer", f"Alex {i}".encode()) for i in range(1, 3)]
    with resume_app(app_client_factory, multi_cassette_client(pg, variants)) as (client, _storage):
        user_id = seed_user(pg, "p@example.com")
        ids = [
            _upload(client, user_id, PDF.replace(b"Alex Engineer", f"Alex {i}".encode())).json()[
                "id"
            ]
            for i in range(3)
        ]
        first = client.get("/api/v1/resumes?limit=2", headers=auth(user_id)).json()
        second = client.get(
            "/api/v1/resumes",
            params={"limit": 2, "cursor": first["nextCursor"]},
            headers=auth(user_id),
        ).json()
        bad = client.get("/api/v1/resumes", params={"cursor": "%%%"}, headers=auth(user_id))
    assert [item["id"] for item in first["items"]] == ids[::-1][:2]  # новые первыми
    assert first["nextCursor"]
    assert [item["id"] for item in second["items"]] == ids[::-1][2:]
    assert second["nextCursor"] is None
    assert bad.status_code == 422


def test_get_resume_file_presign_for_owner(app_client_factory: Any, pg: dict[str, str]) -> None:
    with resume_app(app_client_factory, _pdf_client(pg)) as (client, storage):
        user_id = seed_user(pg, "f@example.com")
        resume_id = _upload(client, user_id).json()["id"]
        response = client.get(f"/api/v1/resumes/{resume_id}/file", headers=auth(user_id))
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {"downloadUrl", "expiresIn", "filename", "contentType"}
    assert body["expiresIn"] == 900  # ≤ 900 (SECURITY §4)
    assert storage.presigned == [(f"users/{user_id}/resumes/{resume_id}/cv.pdf", 900)]


def test_delete_resume_removes_object_and_keeps_confirmed_facts(
    app_client_factory: Any, pg: dict[str, str]
) -> None:
    """Q-8: confirmed-факты переживают удаление (resume_id → NULL), draft — каскад."""
    with resume_app(app_client_factory, _pdf_client(pg)) as (client, storage):
        user_id = seed_user(pg, "del@example.com")
        resume_id = uuid.UUID(_upload(client, user_id).json()["id"])
        base = _fact_base(pg, user_id, resume_id)
        confirmed = seed_fact(
            pg,
            **base,
            fact_type="skill",
            payload={"skill": "Python"},
            source="user_input",
            status="confirmed",
            verified=True,
        )
        draft = seed_fact(
            pg, **base, fact_type="skill", payload={"skill": "Rust"}, source="user_input"
        )
        response = client.delete(f"/api/v1/resumes/{resume_id}", headers=auth(user_id))
    assert response.status_code == 204
    assert fetch_all(pg["admin"], "SELECT 1 FROM resumes") == []
    assert storage.objects == {}
    assert storage.deleted == [f"users/{user_id}/resumes/{resume_id}/cv.pdf"]
    facts = {
        row["id"]: row["resume_id"]
        for row in fetch_all(pg["admin"], "SELECT id, resume_id FROM profile_facts")
    }
    assert facts == {confirmed: None}
    assert draft not in facts
    audit = fetch_all(pg["admin"], "SELECT context FROM audit_events WHERE action='resume.deleted'")
    assert audit == [{"context": {"factsKept": 1}}]


def test_reparse_conflict_while_parsing(app_client_factory: Any, pg: dict[str, str]) -> None:
    with resume_app(app_client_factory, _pdf_client(pg)) as (client, _storage):
        user_id = seed_user(pg, "c@example.com")
        resume_id = _upload(client, user_id).json()["id"]
        run_write(pg["admin"], "UPDATE resumes SET status='parsing'")
        response = client.post(f"/api/v1/resumes/{resume_id}/reparse", headers=auth(user_id))
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "conflict"
    assert response.json()["error"]["details"] == {"status": "parsing"}


def test_reparse_recovers_from_storage_corruption(
    app_client_factory: Any, pg: dict[str, str]
) -> None:
    """Файл в S3 повреждён → failed + parseError; после восстановления reparse → parsed."""
    with resume_app(app_client_factory, _pdf_client(pg)) as (client, storage):
        user_id = seed_user(pg, "r@example.com")
        resume_id = _upload(client, user_id).json()["id"]
        key = f"users/{user_id}/resumes/{resume_id}/cv.pdf"
        original = storage.objects[key]
        storage.objects[key] = (b"%PDF-1.4 broken", "application/pdf")
        first = client.post(f"/api/v1/resumes/{resume_id}/reparse", headers=auth(user_id))
        failed = client.get(f"/api/v1/resumes/{resume_id}", headers=auth(user_id)).json()
        storage.objects[key] = original
        second = client.post(f"/api/v1/resumes/{resume_id}/reparse", headers=auth(user_id))
        recovered = client.get(f"/api/v1/resumes/{resume_id}", headers=auth(user_id)).json()
    assert first.status_code == 202
    assert second.status_code == 202
    assert failed["status"] == "failed"
    assert failed["parseError"]["code"] in {"parse_corrupted", "parse_notext"}
    assert failed["parseError"]["retried"] is False
    assert recovered["status"] == "parsed"
    assert recovered["parseError"] is None


def test_resume_detail_contains_facts_summary(app_client_factory: Any, pg: dict[str, str]) -> None:
    with resume_app(app_client_factory, _pdf_client(pg)) as (client, _storage):
        user_id = seed_user(pg, "fs@example.com")
        resume_id = uuid.UUID(_upload(client, user_id).json()["id"])
        base = _fact_base(pg, user_id, resume_id)
        for skill in ("Python", "FastAPI"):
            seed_fact(pg, **base, fact_type="skill", payload={"skill": skill}, source="user_input")
        seed_fact(
            pg,
            **base,
            fact_type="experience",
            payload={"company": "Acme", "title": "Dev"},
            source="user_input",
            status="confirmed",
            verified=True,
        )
        detail = client.get(f"/api/v1/resumes/{resume_id}", headers=auth(user_id)).json()
    assert detail["factsSummary"] == {
        "total": 3,
        "draft": 2,
        "confirmed": 1,
        "rejected": 0,
        "byType": {"skill": 2, "experience": 1},
    }
