"""S2.5a integration: Facts API — list / ручное добавление / confirm-edit-reject.

Реальная PG (роль cp_app), FakeStorage не нужен. Профили сеются через
career_profile.repository.create (run_with_session), факты — через seed_fact.
"""

import asyncio
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.modules.career_profile import repository as profile_repo
from tests.conftest import _truncate, fetch_all
from tests.helpers.auth import auth, run_with_session, seed_fact, seed_user

PROFILE_VERSION_SQL = "SELECT version FROM career_profiles WHERE id = :id"


@pytest.fixture(autouse=True)
def _clean(pg: dict[str, str]) -> Iterator[None]:
    asyncio.run(_truncate(pg["admin"]))
    yield
    asyncio.run(_truncate(pg["admin"]))


def _seed_profile(pg: dict[str, str], user_id: uuid.UUID) -> uuid.UUID:
    result = run_with_session(pg, lambda session: profile_repo.create(session, user_id=user_id))
    return result.id


def _seed_skill(
    pg: dict[str, str],
    user_id: uuid.UUID,
    profile_id: uuid.UUID,
    *,
    skill: str = "Python",
    skill_id: str | None = "python",
    source: str = "user_input",
    status: str = "draft",
    created_at: datetime | None = None,
    evidence: list[dict[str, Any]] | None = None,
    resume_id: uuid.UUID | None = None,
) -> uuid.UUID:
    fields: dict[str, Any] = {
        "user_id": user_id,
        "career_profile_id": profile_id,
        "fact_type": "skill",
        "payload": {"skill": skill, "skill_id": skill_id, "category": "language"},
        "source": source,
        "status": status,
    }
    if created_at is not None:
        fields["created_at"] = created_at
    if evidence is not None:
        fields["evidence"] = evidence
    if resume_id is not None:
        fields["resume_id"] = resume_id
    return seed_fact(pg, **fields)


def _get(
    client: TestClient, token_user: uuid.UUID, profile_id: uuid.UUID, params: Any = None
) -> Any:
    return client.get(
        f"/api/v1/career-profiles/{profile_id}/facts", headers=auth(token_user), params=params
    )


def _post(
    client: TestClient, token_user: uuid.UUID, profile_id: uuid.UUID, payload: dict[str, Any]
) -> Any:
    return client.post(
        f"/api/v1/career-profiles/{profile_id}/facts", headers=auth(token_user), json=payload
    )


def _patch(
    client: TestClient, token_user: uuid.UUID, fact_id: uuid.UUID, body: dict[str, Any]
) -> Any:
    return client.patch(f"/api/v1/facts/{fact_id}", headers=auth(token_user), json=body)


def _patch_action(
    client: TestClient,
    token_user: uuid.UUID,
    fact_id: uuid.UUID,
    action: str,
    expected_updated_at: str,
    payload_edits: dict[str, Any] | None = None,
) -> Any:
    body: dict[str, Any] = {"action": action, "expectedUpdatedAt": expected_updated_at}
    if payload_edits is not None:
        body["payloadEdits"] = payload_edits
    return _patch(client, token_user, fact_id, body)


def test_manual_fact_is_confirmed_user_input(app_client_factory: Any, pg: dict[str, str]) -> None:
    client, _storage = app_client_factory()
    with client:
        user_id = seed_user(pg, "add@example.com")
        profile_id = _seed_profile(pg, user_id)
        response = _post(
            client,
            user_id,
            profile_id,
            {"factType": "skill", "payload": {"skill": "Python", "level": "advanced"}},
        )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["status"] == "confirmed"
    assert body["verified"] is True
    assert body["source"] == "user_input"
    assert body["evidence"] == []
    assert body["payload"]["skillId"] == "python"  # справочник сервера
    assert body["payload"]["level"] == "advanced"
    assert body["confidence"] is None
    audit = fetch_all(pg["admin"], "SELECT action FROM audit_events WHERE action='fact.added'")
    assert len(audit) == 1


def test_manual_fact_validation(app_client_factory: Any, pg: dict[str, str]) -> None:
    client, _storage = app_client_factory()
    with client:
        user_id = seed_user(pg, "val@example.com")
        profile_id = _seed_profile(pg, user_id)
        empty = _post(client, user_id, profile_id, {"factType": "skill", "payload": {"skill": ""}})
        bad_month = _post(
            client,
            user_id,
            profile_id,
            {
                "factType": "experience",
                "payload": {"company": "Acme", "title": "Dev", "start": "2021-13"},
            },
        )
        unknown_type = _post(
            client, user_id, profile_id, {"factType": "position", "payload": {"name": "x"}}
        )
        extra_key = _post(
            client,
            user_id,
            profile_id,
            {"factType": "skill", "payload": {"skill": "Go", "hack": True}},
        )
    assert empty.status_code == 422
    assert bad_month.status_code == 422
    assert unknown_type.status_code == 422
    assert extra_key.status_code == 422
    assert fetch_all(pg["admin"], "SELECT 1 FROM profile_facts") == []


def test_tenant_isolation(app_client_factory: Any, pg: dict[str, str]) -> None:
    client, _storage = app_client_factory()
    with client:
        owner = seed_user(pg, "own@example.com")
        stranger = seed_user(pg, "str@example.com")
        profile_id = _seed_profile(pg, owner)
        fact_id = _seed_skill(pg, owner, profile_id)
        stranger_list = _get(client, stranger, profile_id)
        stranger_post = _post(
            client, stranger, profile_id, {"factType": "skill", "payload": {"skill": "X"}}
        )
        stranger_patch = _patch_action(client, stranger, fact_id, "confirm", "2026-01-01T00:00:00Z")
        invalid_uuid = client.get(
            "/api/v1/career-profiles/not-a-uuid/facts", headers=auth(stranger)
        )
    assert stranger_list.status_code == 404
    assert stranger_post.status_code == 404
    assert stranger_patch.status_code == 404
    assert invalid_uuid.status_code == 422


def test_confirm_draft(app_client_factory: Any, pg: dict[str, str]) -> None:
    client, _storage = app_client_factory()
    with client:
        user_id = seed_user(pg, "conf@example.com")
        profile_id = _seed_profile(pg, user_id)
        fact_id = _seed_skill(pg, user_id, profile_id)
        listing = _get(client, user_id, profile_id)
        fact = listing.json()["items"][0]
        response = _patch_action(client, user_id, fact_id, "confirm", fact["updatedAt"])
        assert response.status_code == 200, response.text
        after = _get(client, user_id, profile_id).json()["items"][0]
    assert after["status"] == "confirmed"
    assert after["verified"] is True
    assert after["verifiedAt"] is not None
    version = fetch_all(pg["admin"], PROFILE_VERSION_SQL, {"id": str(profile_id)})
    assert version[0]["version"] == 2  # 1 + confirm
    audit = fetch_all(pg["admin"], "SELECT action FROM audit_events WHERE action='fact.confirmed'")
    assert len(audit) == 1


def test_confirm_with_payload_edits(app_client_factory: Any, pg: dict[str, str]) -> None:
    client, _storage = app_client_factory()
    with client:
        user_id = seed_user(pg, "cedit@example.com")
        profile_id = _seed_profile(pg, user_id)
        resume_id = uuid.uuid4()
        fact_id = seed_fact(
            pg,
            user_id=user_id,
            career_profile_id=profile_id,
            fact_type="experience",
            payload={
                "company": "Acme Corp",
                "company_norm": "acme",
                "title": "Dev",
                "start": "2021-03",
                "end": None,
                "employment": None,
            },
            source="llm_extraction",
            status="draft",
            evidence=[
                {"resume_id": str(resume_id), "section": "experience", "quote": "Dev at Acme"}
            ],
        )
        listing = _get(client, user_id, profile_id)
        updated_at = listing.json()["items"][0]["updatedAt"]
        response = _patch_action(
            client, user_id, fact_id, "confirm", updated_at, payload_edits={"end": "2025-11"}
        )
        assert response.status_code == 200, response.text
    assert response.json()["payload"]["end"] == "2025-11"
    # company_norm — server-only поле: в API-payload не отдаётся, но в БД пересчитан
    stored = fetch_all(
        pg["admin"],
        "SELECT payload->>'company_norm' AS norm FROM profile_facts WHERE id = :id",
        {"id": str(fact_id)},
    )
    assert stored[0]["norm"] == "acme"


def test_edit_draft_supersedes(app_client_factory: Any, pg: dict[str, str]) -> None:
    client, _storage = app_client_factory()
    with client:
        user_id = seed_user(pg, "ed@example.com")
        profile_id = _seed_profile(pg, user_id)
        resume_id = uuid.uuid4()
        fact_id = seed_fact(
            pg,
            user_id=user_id,
            career_profile_id=profile_id,
            fact_type="skill",
            payload={"skill": "Python", "skill_id": "python", "category": "language"},
            source="llm_extraction",
            status="draft",
            evidence=[
                {"resume_id": str(resume_id), "section": "skills", "quote": "Python, FastAPI"}
            ],
        )
        updated_at = _get(client, user_id, profile_id).json()["items"][0]["updatedAt"]
        response = _patch_action(
            client, user_id, fact_id, "edit", updated_at, payload_edits={"level": "expert"}
        )
        assert response.status_code == 200, response.text
        new_fact = response.json()
    assert new_fact["source"] == "merge"  # llm_extraction -> merge
    assert new_fact["status"] == "draft"
    assert new_fact["verified"] is False
    assert new_fact["payload"]["level"] == "expert"
    assert new_fact["evidence"][0]["resumeId"] == str(resume_id)
    old = fetch_all(
        pg["admin"],
        "SELECT status, superseded_by FROM profile_facts WHERE id = :id",
        {"id": str(fact_id)},
    )[0]
    assert old["status"] == "superseded"
    assert str(old["superseded_by"]) == new_fact["id"]
    version = fetch_all(pg["admin"], PROFILE_VERSION_SQL, {"id": str(profile_id)})
    assert version[0]["version"] == 1  # edit draft не меняет набор confirmed


def test_edit_confirmed_stays_confirmed(app_client_factory: Any, pg: dict[str, str]) -> None:
    client, _storage = app_client_factory()
    with client:
        user_id = seed_user(pg, "ec@example.com")
        profile_id = _seed_profile(pg, user_id)
        fact_id = _seed_skill(pg, user_id, profile_id, status="confirmed")
        updated_at = _get(client, user_id, profile_id).json()["items"][0]["updatedAt"]
        response = _patch_action(client, user_id, fact_id, "edit", updated_at)
        assert response.status_code == 200, response.text
        new_fact = response.json()
    assert new_fact["status"] == "confirmed"
    assert new_fact["verified"] is True
    assert new_fact["verifiedAt"] is not None
    old = fetch_all(
        pg["admin"], "SELECT status FROM profile_facts WHERE id = :id", {"id": str(fact_id)}
    )
    assert old[0]["status"] == "superseded"
    version = fetch_all(pg["admin"], PROFILE_VERSION_SQL, {"id": str(profile_id)})
    assert version[0]["version"] == 2


def test_reject(app_client_factory: Any, pg: dict[str, str]) -> None:
    client, _storage = app_client_factory()
    with client:
        user_id = seed_user(pg, "rej@example.com")
        profile_id = _seed_profile(pg, user_id)
        draft_id = _seed_skill(pg, user_id, profile_id, skill="Rust", skill_id=None)
        confirmed_id = _seed_skill(
            pg, user_id, profile_id, skill="Go", skill_id="go", status="confirmed"
        )
        draft_updated = _get(client, user_id, profile_id, params={"status": "draft"}).json()[
            "items"
        ][0]["updatedAt"]
        first = _patch_action(client, user_id, draft_id, "reject", draft_updated)
        confirmed_updated = _get(
            client, user_id, profile_id, params={"status": "confirmed"}
        ).json()["items"][0]["updatedAt"]
        second = _patch_action(client, user_id, confirmed_id, "reject", confirmed_updated)
        assert first.status_code == 200 and second.status_code == 200
    assert first.json()["status"] == "rejected"
    assert second.json()["status"] == "rejected"
    version = fetch_all(pg["admin"], PROFILE_VERSION_SQL, {"id": str(profile_id)})
    assert version[0]["version"] == 2  # только reject confirmed инкрементирует


def test_invalid_transition_is_422(app_client_factory: Any, pg: dict[str, str]) -> None:
    client, _storage = app_client_factory()
    with client:
        user_id = seed_user(pg, "tr@example.com")
        profile_id = _seed_profile(pg, user_id)
        confirmed_id = _seed_skill(pg, user_id, profile_id, status="confirmed")
        rejected_id = _seed_skill(
            pg, user_id, profile_id, skill="Rej", skill_id=None, status="rejected"
        )
        confirmed_updated = _get(
            client, user_id, profile_id, params={"status": "confirmed"}
        ).json()["items"][0]["updatedAt"]
        rejected_updated = _get(client, user_id, profile_id, params={"status": "rejected"}).json()[
            "items"
        ][0]["updatedAt"]
        double_confirm = _patch_action(client, user_id, confirmed_id, "confirm", confirmed_updated)
        edit_rejected = _patch_action(client, user_id, rejected_id, "edit", rejected_updated)
    assert double_confirm.status_code == 422
    assert double_confirm.json()["error"]["code"] == "domain_rule_violation"
    assert edit_rejected.status_code == 422
    assert edit_rejected.json()["error"]["code"] == "domain_rule_violation"


def test_optimistic_lock_conflict(app_client_factory: Any, pg: dict[str, str]) -> None:
    client, _storage = app_client_factory()
    with client:
        user_id = seed_user(pg, "lock@example.com")
        profile_id = _seed_profile(pg, user_id)
        fact_id = _seed_skill(pg, user_id, profile_id)
        stale = _patch_action(client, user_id, fact_id, "confirm", "2020-01-01T00:00:00Z")
        missing = _patch(client, user_id, fact_id, {"action": "confirm"})
    assert stale.status_code == 409
    details = stale.json()["error"]["details"]
    assert details.get("currentUpdatedAt")
    assert missing.status_code == 422  # expectedUpdatedAt обязателен


def test_list_filters_and_keyset(app_client_factory: Any, pg: dict[str, str]) -> None:
    client, _storage = app_client_factory()
    with client:
        user_id = seed_user(pg, "list@example.com")
        profile_id = _seed_profile(pg, user_id)
        for index in range(3):
            _seed_skill(
                pg,
                user_id,
                profile_id,
                skill=f"Skill{index}",
                skill_id=None,
                created_at=datetime(2026, 12, 1, index, tzinfo=UTC),
            )
        seed_fact(
            pg,
            user_id=user_id,
            career_profile_id=profile_id,
            fact_type="experience",
            payload={"company": "Acme", "company_norm": "acme", "title": "Dev"},
            source="user_input",
            status="confirmed",
            verified=True,
            created_at=datetime(2026, 12, 1, 5, tzinfo=UTC),
        )
        filtered = _get(client, user_id, profile_id, params={"type": "skill", "status": "draft"})
        page1 = _get(client, user_id, profile_id, params={"limit": 2})
        page2 = _get(
            client, user_id, profile_id, params={"limit": 2, "cursor": page1.json()["nextCursor"]}
        )
    skill_items = filtered.json()["items"]
    assert len(skill_items) == 3
    assert all(item["factType"] == "skill" and item["status"] == "draft" for item in skill_items)
    assert [item["payload"]["skill"] for item in skill_items] == ["Skill0", "Skill1", "Skill2"]
    combined = [
        item["payload"].get("skill") or item["payload"].get("company")
        for item in page1.json()["items"] + page2.json()["items"]
    ]
    assert combined == ["Skill0", "Skill1", "Skill2", "Acme"]  # ASC, новые последними
    assert page1.json()["nextCursor"]
    assert page2.json()["nextCursor"] is None


def test_facts_available_for_inactive_profile(app_client_factory: Any, pg: dict[str, str]) -> None:
    client, _storage = app_client_factory()
    with client:
        user_id = seed_user(pg, "ina@example.com")
        profile_id = _seed_profile(pg, user_id)  # Default: is_active=false
        _seed_skill(pg, user_id, profile_id)
        response = _get(client, user_id, profile_id)
    assert response.status_code == 200
    assert len(response.json()["items"]) == 1
