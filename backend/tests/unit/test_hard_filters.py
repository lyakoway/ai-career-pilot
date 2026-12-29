"""Тесты validate_hard_filters (S2.5b, DATABASE §3.2.1): 6 типов + матрица ошибок."""

import pytest

from app.core.errors import ValidationError
from app.modules.career_profile.schemas import validate_hard_filters

BASE = {"severity": "disqualify"}


def _first_msg(exc_info: pytest.ExceptionInfo[ValidationError]) -> str:
    return str(exc_info.value.details["errors"][0]["msg"])


def test_all_six_types_accepted() -> None:
    filters = [
        {"type": "work_format", "op": "require_any", "values": ["remote"], **BASE},
        {"type": "excluded_companies", "op": "exclude", "values": ["Акме ООО", "Acme Inc"], **BASE},
        {"type": "salary_min", "op": ">=", "value": 250000, "currency": "RUB", **BASE},
        {"type": "visa_sponsorship", "op": "required", **BASE},
        {"type": "job_language", "op": "in", "values": ["en", "ru"], "severity": "warn"},
        {"type": "max_commute", "op": "<=", "value": "hybrid_2_days", "severity": "warn"},
    ]
    assert validate_hard_filters(filters) == filters


def test_unknown_type_rejected() -> None:
    with pytest.raises(ValidationError) as exc_info:
        validate_hard_filters([{"type": "mystic_filter", "op": "exclude", **BASE}])
    assert exc_info.value.details["errors"][0]["loc"] == ["hardFilters", 0]
    assert "unknown filter type" in _first_msg(exc_info)


def test_wrong_op_for_type_rejected() -> None:
    with pytest.raises(ValidationError) as exc_info:
        validate_hard_filters([{"type": "work_format", "op": ">=", "values": ["remote"], **BASE}])
    assert "is not allowed" in _first_msg(exc_info)


def test_empty_values_rejected() -> None:
    with pytest.raises(ValidationError) as exc_info:
        validate_hard_filters(
            [{"type": "excluded_companies", "op": "exclude", "values": [], **BASE}]
        )
    assert "non-empty list" in _first_msg(exc_info)


def test_work_format_duplicates_and_extra_value_rejected() -> None:
    with pytest.raises(ValidationError) as duplicates:
        validate_hard_filters(
            [{"type": "work_format", "op": "require_any", "values": ["remote", "remote"], **BASE}]
        )
    assert "1..3 unique" in _first_msg(duplicates)
    with pytest.raises(ValidationError) as extra:
        validate_hard_filters(
            [{"type": "work_format", "op": "require_any", "values": ["remote"], "value": 5, **BASE}]
        )
    assert "value/currency" in _first_msg(extra)


def test_salary_min_rules() -> None:
    with pytest.raises(ValidationError) as zero:
        validate_hard_filters([{"type": "salary_min", "op": ">=", "value": 0, **BASE}])
    assert "integer > 0" in _first_msg(zero)
    with pytest.raises(ValidationError) as currency:
        validate_hard_filters(
            [{"type": "salary_min", "op": ">=", "value": 100, "currency": "rub", **BASE}]
        )
    assert "ISO-4217" in _first_msg(currency)
    with pytest.raises(ValidationError) as values:
        validate_hard_filters(
            [{"type": "salary_min", "op": ">=", "value": 100, "values": ["x"], **BASE}]
        )
    assert "no values" in _first_msg(values)


def test_visa_takes_nothing() -> None:
    with pytest.raises(ValidationError) as exc_info:
        validate_hard_filters(
            [{"type": "visa_sponsorship", "op": "required", "value": True, **BASE}]
        )
    assert "no values/value/currency" in _first_msg(exc_info)


def test_job_language_codes() -> None:
    with pytest.raises(ValidationError) as uppercase:
        validate_hard_filters([{"type": "job_language", "op": "in", "values": ["EN"], **BASE}])
    assert "ISO-639-1" in _first_msg(uppercase)
    with pytest.raises(ValidationError) as too_many:
        validate_hard_filters([{"type": "job_language", "op": "in", "values": ["en"] * 11, **BASE}])
    assert "up to 10" in _first_msg(too_many)


def test_max_commute_levels() -> None:
    with pytest.raises(ValidationError) as wrong_level:
        validate_hard_filters([{"type": "max_commute", "op": "<=", "value": "onsite", **BASE}])
    assert "max_commute value" in _first_msg(wrong_level)
    with pytest.raises(ValidationError) as currency:
        validate_hard_filters(
            [{"type": "max_commute", "op": "<=", "value": "remote_only", "currency": "RUB", **BASE}]
        )
    assert "no currency" in _first_msg(currency)


def test_severity_required() -> None:
    with pytest.raises(ValidationError) as exc_info:
        validate_hard_filters([{"type": "visa_sponsorship", "op": "required"}])
    assert "severity" in _first_msg(exc_info)


def test_second_index_reported() -> None:
    filters = [
        {"type": "visa_sponsorship", "op": "required", **BASE},
        {"type": "nope", "op": "exclude", **BASE},
    ]
    with pytest.raises(ValidationError) as exc_info:
        validate_hard_filters(filters)
    assert exc_info.value.details["errors"][0]["loc"] == ["hardFilters", 1]
