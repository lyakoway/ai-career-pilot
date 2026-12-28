"""Тесты company_norm / build_payload / fact_dates (S2.4a §12)."""

from datetime import date

import pytest

from app.modules.resume_intelligence.analyzer.normalize import (
    build_payload,
    company_norm,
    fact_dates,
)
from app.modules.resume_intelligence.analyzer.skills import SkillCatalog


@pytest.fixture
def catalog() -> SkillCatalog:
    return SkillCatalog.default()


def test_company_norm_strips_legal_suffixes_and_quotes() -> None:
    assert company_norm("ООО «Ромашка»") == "ромашка"
    assert company_norm("Ромашка ООО") == "ромашка"
    assert company_norm("Acme Corp.") == "acme"
    assert company_norm("Acme") == "acme"
    assert company_norm("The Gmbh,") == "the"
    assert company_norm("ООО") == ""
    assert company_norm("") == ""


def test_build_payload_experience() -> None:
    payload = build_payload(
        "experience",
        {
            "company": "ООО «Ромашка»",
            "title": "Dev",
            "start": "2021-03",
            "end": "present",
            "employment": "full_time",
        },
        None,
    )
    assert payload == {
        "company": "ООО «Ромашка»",
        "company_norm": "ромашка",
        "title": "Dev",
        "start": "2021-03",
        "end": None,
        "employment": "full_time",
    }


def test_build_payload_skill_uses_catalog(catalog: SkillCatalog) -> None:
    assert build_payload("skill", {"skill": "PyTorch ", "level": "advanced"}, catalog) == {
        "skill": "PyTorch",
        "skill_id": "pytorch",
        "category": "ml_ai",
        "level": "advanced",
    }
    unknown = build_payload("skill", {"skill": "Суперфреймворк"}, catalog)
    assert unknown["skill_id"] is None and unknown["category"] is None


def test_build_payload_project_accepts_string_and_list() -> None:
    payload = build_payload(
        "project",
        {"name": "RAG bot", "highlights": "cut deflection", "stack": ["fastapi", " pgvector "]},
        None,
    )
    assert payload["highlights"] == ["cut deflection"]
    assert payload["stack"] == ["fastapi", "pgvector"]


def test_build_payload_education() -> None:
    payload = build_payload(
        "education", {"institution": "МГУ", "program": "CS", "start": "2015", "end": "2019"}, None
    )
    assert payload["start"] == "2015" and payload["end"] == "2019"


def test_build_payload_missing_required_field_raises() -> None:
    with pytest.raises(ValueError, match="company"):
        build_payload("experience", {"title": "x"}, None)
    with pytest.raises(ValueError, match="name"):
        build_payload("project", {"name": "  "}, None)


def test_build_payload_unknown_fact_type_raises() -> None:
    with pytest.raises(ValueError, match="unknown fact_type"):
        build_payload("language", {"skill": "x"}, None)


def test_fact_dates() -> None:
    assert fact_dates("experience", {"start": "2021-03", "end": "2024-06"}) == (
        date(2021, 3, 1),
        date(2024, 6, 1),
    )
    assert fact_dates("experience", {"start": "2021-03", "end": "present"}) == (
        date(2021, 3, 1),
        None,
    )
    assert fact_dates("education", {"start": "2019", "end": None}) == (date(2019, 1, 1), None)
    assert fact_dates("skill", {}) == (None, None)
    assert fact_dates("project", {}) == (None, None)
