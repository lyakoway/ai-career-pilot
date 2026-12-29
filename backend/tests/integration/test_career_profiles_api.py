"""S2.5b integration: Career Profiles API — CRUD, hard filters, activate, guarded delete (D-7)."""

import asyncio
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.conftest import _truncate, fetch_all
from tests.helpers.auth import auth, seed_user
from tests.helpers.files import make_pdf

PDF = make_pdf(["Alex Engineer", "Skills", "Python, FastAPI"])

VALID_CREATE = {
    "name": "AI Engineer",
    "targetRoles": [{"role": "AI Engineer", "seniority": "senior"}],
    "salaryMin": 200000,
    "salaryMax": 400000,
    "currency": "RUB",
    "locations": [{"country": "RU", "city": "Москва"}, {"country": "any", "remote": True}],
    "workFormats": ["remote", "hybrid"],
    "employmentTypes": ["full_time", "b2b"],
    "relocation": {"willing": True, "regions": ["EU"]},
    "languages": [{"lang": "en", "level": "b2+"}],
    "hardFilters": [
        {
            "type": "work_format",
            "op": "require_any",
            "values": ["remote"],
            "severity": "disqualify",
        },
        {"type": "salary_min", "op": ">=", "value": 250000, "currency": "RUB", "severity": "warn"},
    ],
}


@pytest.fixture(autouse=True)
def _clean(pg: dict[str, str]) -> Iterator[None]:
    asyncio.run(_truncate(pg["admin"]))
    yield
    asyncio.run(_truncate(pg["admin"]))


def _upload(client: TestClient, user_id: uuid.UUID) -> Any:
    return client.post(
        "/api/v1/resumes",
        headers=auth(user_id),
        files={"resume": ("cv.pdf", PDF, "application/pdf")},
    )


def test_create_and_get_profile(app_client_factory: Any, pg: dict[str, str]) -> None:
    client, _storage = app_client_factory()
    with client:
        user_id = seed_user(pg, "cg@example.com")
        created = client.post("/api/v1/career-profiles", headers=auth(user_id), json=VALID_CREATE)
        assert created.status_code == 201, created.text
        body = created.json()
        profile_id = body["id"]
        fetched = client.get(f"/api/v1/career-profiles/{profile_id}", headers=auth(user_id)).json()
        listing = client.get("/api/v1/career-profiles", headers=auth(user_id)).json()
    assert body["name"] == "AI Engineer"
    assert body["currency"] == "RUB"
    assert body["isActive"] is False
    assert body["version"] == 1
    assert body["salaryMin"] == 200000 and body["salaryMax"] == 400000
    assert body["relocation"] == {"willing": True, "regions": ["EU"]}
    assert fetched == body
    assert [item["id"] for item in listing["items"]] == [profile_id]
    assert listing["nextCursor"] is None


def test_create_validation(app_client_factory: Any, pg: dict[str, str]) -> None:
    client, _storage = app_client_factory()
    with client:
        user_id = seed_user(pg, "cv@example.com")
        empty_name = client.post(
            "/api/v1/career-profiles", headers=auth(user_id), json={**VALID_CREATE, "name": ""}
        )
        inverted = client.post(
            "/api/v1/career-profiles",
            headers=auth(user_id),
            json={**VALID_CREATE, "salaryMin": 500000, "salaryMax": 100000},
        )
        bad_currency = client.post(
            "/api/v1/career-profiles",
            headers=auth(user_id),
            json={**VALID_CREATE, "currency": "rub"},
        )
        bad_format = client.post(
            "/api/v1/career-profiles",
            headers=auth(user_id),
            json={**VALID_CREATE, "workFormats": ["office"]},
        )
    assert empty_name.status_code == 422
    assert inverted.status_code == 422
    assert bad_currency.status_code == 422
    assert bad_format.status_code == 422


ALL_FILTERS = [
    {
        "type": "work_format",
        "op": "require_any",
        "values": ["remote", "hybrid"],
        "severity": "warn",
    },
    {
        "type": "excluded_companies",
        "op": "exclude",
        "values": ["Акме ООО"],
        "severity": "disqualify",
    },
    {"type": "salary_min", "op": ">=", "value": 300000, "currency": "RUB", "severity": "warn"},
    {"type": "visa_sponsorship", "op": "required", "severity": "disqualify"},
    {"type": "job_language", "op": "in", "values": ["en"], "severity": "warn"},
    {"type": "max_commute", "op": "<=", "value": "hybrid_3_days", "severity": "disqualify"},
]


def test_hard_filters_accepted_and_stored(app_client_factory: Any, pg: dict[str, str]) -> None:
    client, _storage = app_client_factory()
    with client:
        user_id = seed_user(pg, "hf@example.com")
        created = client.post(
            "/api/v1/career-profiles",
            headers=auth(user_id),
            json={**VALID_CREATE, "hardFilters": ALL_FILTERS},
        )
        assert created.status_code == 201, created.text
        fetched = client.get(
            f"/api/v1/career-profiles/{created.json()['id']}", headers=auth(user_id)
        ).json()
    assert fetched["hardFilters"] == ALL_FILTERS


def test_hard_filters_rejected(app_client_factory: Any, pg: dict[str, str]) -> None:
    client, _storage = app_client_factory()
    with client:
        user_id = seed_user(pg, "hfr@example.com")
        response = client.post(
            "/api/v1/career-profiles",
            headers=auth(user_id),
            json={
                **VALID_CREATE,
                "hardFilters": [{"type": "astro", "op": "exclude", "severity": "warn"}],
            },
        )
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["details"]["errors"][0]["loc"] == ["hardFilters", 0]


def test_patch_bumps_version_only_on_change(app_client_factory: Any, pg: dict[str, str]) -> None:
    client, _storage = app_client_factory()
    with client:
        user_id = seed_user(pg, "pv@example.com")
        profile_id = client.post(
            "/api/v1/career-profiles", headers=auth(user_id), json=VALID_CREATE
        ).json()["id"]
        same = client.patch(
            f"/api/v1/career-profiles/{profile_id}",
            headers=auth(user_id),
            json={"name": "AI Engineer"},
        )
        changed = client.patch(
            f"/api/v1/career-profiles/{profile_id}",
            headers=auth(user_id),
            json={"name": "Frontend + AI"},
        )
    assert same.status_code == 200 and same.json()["version"] == 1
    assert changed.json()["name"] == "Frontend + AI"
    assert changed.json()["version"] == 2


def test_patch_is_active_is_rejected(app_client_factory: Any, pg: dict[str, str]) -> None:
    client, _storage = app_client_factory()
    with client:
        user_id = seed_user(pg, "pa@example.com")
        profile_id = client.post(
            "/api/v1/career-profiles", headers=auth(user_id), json=VALID_CREATE
        ).json()["id"]
        response = client.patch(
            f"/api/v1/career-profiles/{profile_id}", headers=auth(user_id), json={"isActive": True}
        )
    assert response.status_code == 422  # isActive в схеме нет (extra=forbid)


def test_activate_switches_single_active(app_client_factory: Any, pg: dict[str, str]) -> None:
    client, _storage = app_client_factory()
    with client:
        user_id = seed_user(pg, "act@example.com")
        first = client.post(
            "/api/v1/career-profiles", headers=auth(user_id), json=VALID_CREATE
        ).json()
        second = client.post(
            "/api/v1/career-profiles",
            headers=auth(user_id),
            json={**VALID_CREATE, "name": "Second"},
        ).json()
        activate_first = client.post(
            f"/api/v1/career-profiles/{first['id']}/activate", headers=auth(user_id)
        )
        activate_second = client.post(
            f"/api/v1/career-profiles/{second['id']}/activate", headers=auth(user_id)
        )
        listing = client.get("/api/v1/career-profiles", headers=auth(user_id)).json()
    assert activate_first.status_code == 200 and activate_first.json()["isActive"] is True
    assert activate_second.status_code == 200 and activate_second.json()["isActive"] is True
    active_states = {item["id"]: item["isActive"] for item in listing["items"]}
    assert active_states == {first["id"]: False, second["id"]: True}
    assert activate_second.json()["activatedAt"] is not None
    audit = fetch_all(
        pg["admin"], "SELECT action FROM audit_events WHERE action='career_profile.activated'"
    )
    assert len(audit) == 2


def test_delete_requires_confirm(app_client_factory: Any, pg: dict[str, str]) -> None:
    client, storage = app_client_factory()
    with client:
        user_id = seed_user(pg, "dc@example.com")
        _upload(client, user_id)  # создаёт Default-профиль + резюме + S3-объект
        rows = fetch_all(pg["admin"], "SELECT career_profile_id FROM resumes")
        assert rows
        profile_id = str(rows[0]["career_profile_id"])
        response = client.delete(f"/api/v1/career-profiles/{profile_id}", headers=auth(user_id))
    assert response.status_code == 422
    details = response.json()["error"]["details"]
    assert details["confirmRequired"] is True
    assert details["resumes"] == 1
    assert details["facts"] >= 0
    assert fetch_all(pg["admin"], "SELECT 1 FROM career_profiles")
    assert storage.objects  # ничего не удалено


def test_delete_with_confirm_removes_resumes_and_objects(
    app_client_factory: Any, pg: dict[str, str]
) -> None:
    client, storage = app_client_factory()
    with client:
        user_id = seed_user(pg, "del@example.com")
        _upload(client, user_id)  # создаёт Default-профиль + резюме + S3-объект
        rows = fetch_all(pg["admin"], "SELECT career_profile_id, id FROM resumes")
        profile_id = str(rows[0]["career_profile_id"])
        resume_id = str(rows[0]["id"])
        response = client.delete(
            f"/api/v1/career-profiles/{profile_id}",
            headers=auth(user_id),
            params={"confirm": "true"},
        )
    assert response.status_code == 204, response.text
    assert fetch_all(pg["admin"], "SELECT 1 FROM career_profiles") == []
    assert fetch_all(pg["admin"], "SELECT 1 FROM resumes") == []
    assert fetch_all(pg["admin"], "SELECT 1 FROM profile_facts") == []
    assert f"users/{user_id}/resumes/{resume_id}/" in storage.deleted_prefixes
    audit = fetch_all(
        pg["admin"], "SELECT context FROM audit_events WHERE action='career_profile.deleted'"
    )
    assert audit and audit[0]["context"]["resumes"] == 1


def test_tenant_isolation_matrix(app_client_factory: Any, pg: dict[str, str]) -> None:
    client, _storage = app_client_factory()
    with client:
        owner = seed_user(pg, "own@example.com")
        stranger = seed_user(pg, "str@example.com")
        profile_id = client.post(
            "/api/v1/career-profiles", headers=auth(owner), json=VALID_CREATE
        ).json()["id"]
        headers = auth(stranger)
        results = {
            "get": client.get(f"/api/v1/career-profiles/{profile_id}", headers=headers).status_code,
            "patch": client.patch(
                f"/api/v1/career-profiles/{profile_id}", headers=headers, json={"name": "X"}
            ).status_code,
            "delete": client.delete(
                f"/api/v1/career-profiles/{profile_id}", headers=headers
            ).status_code,
            "activate": client.post(
                f"/api/v1/career-profiles/{profile_id}/activate", headers=headers
            ).status_code,
            "facts": client.get(
                f"/api/v1/career-profiles/{profile_id}/facts", headers=headers
            ).status_code,
        }
        listing = client.get("/api/v1/career-profiles", headers=headers).json()
    assert results == {"get": 404, "patch": 404, "delete": 404, "activate": 404, "facts": 404}
    assert listing == {"items": [], "nextCursor": None}
