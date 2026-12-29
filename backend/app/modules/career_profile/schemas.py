"""Pydantic-валидация полей профиля и hard filters (DATABASE §3.2, §3.2.1; API_SPEC §2.3).

Чистый модуль: только модели и validate_hard_filters (unit-тесты без БД).
"""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.errors import ValidationError

__all__ = [
    "CareerProfileCreateIn",
    "CareerProfilePatchIn",
    "validate_hard_filters",
]

_SEVERITIES = ("disqualify", "warn")
_COMMUTE_LEVELS = ("remote_only", "hybrid_1_day", "hybrid_2_days", "hybrid_3_days", "onsite_ok")


def _model_config() -> ConfigDict:
    return ConfigDict(extra="forbid", populate_by_name=True)


class TargetRole(BaseModel):
    model_config = _model_config()

    role: str = Field(min_length=1, max_length=100)
    seniority: (
        Literal["intern", "junior", "middle", "senior", "lead", "principal", "staff"] | None
    ) = None


class LocationItem(BaseModel):
    model_config = _model_config()

    country: str = Field(pattern=r"^(?:[A-Z]{2}|any)$")
    city: str | None = Field(default=None, max_length=100)
    remote: bool | None = None


class LanguageItem(BaseModel):
    model_config = _model_config()

    lang: str = Field(pattern=r"^[a-z]{2}$")
    level: str | None = Field(default=None, max_length=8)


class RelocationIn(BaseModel):
    model_config = _model_config()

    willing: bool = False
    regions: list[str] = Field(default_factory=list)


class CareerProfileCreateIn(BaseModel):
    """Все поля опциональны, кроме name; значения по умолчанию как в БД (DATABASE §3.2)."""

    model_config = _model_config()

    name: str = Field(min_length=1, max_length=200)
    target_roles: list[TargetRole] = Field(default_factory=list, alias="targetRoles", max_length=20)
    salary_min: int | None = Field(default=None, ge=0, alias="salaryMin")
    salary_max: int | None = Field(default=None, ge=0, alias="salaryMax")
    currency: str = Field(default="RUB", pattern=r"^[A-Z]{3}$")
    locations: list[LocationItem] = Field(default_factory=list)
    work_formats: list[Literal["remote", "hybrid", "onsite"]] = Field(
        default_factory=list, alias="workFormats"
    )
    employment_types: list[Literal["full_time", "part_time", "contract", "b2b"]] = Field(
        default_factory=list, alias="employmentTypes"
    )
    relocation: RelocationIn = Field(default_factory=RelocationIn)
    languages: list[LanguageItem] = Field(default_factory=list)
    hard_filters: list[dict[str, Any]] = Field(default_factory=list, alias="hardFilters")
    settings: dict[str, Any] = Field(default_factory=dict)

    @field_validator("work_formats", "employment_types")
    @classmethod
    def _no_duplicates(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("duplicate values")
        return value

    @field_validator("salary_min", "salary_max")
    @classmethod
    def _non_negative(cls, value: int | None) -> int | None:
        if value is not None and value < 0:
            raise ValueError("salary must be >= 0")
        return value

    @model_validator(mode="after")
    def _salary_range(self) -> "CareerProfileCreateIn":
        if (
            self.salary_min is not None
            and self.salary_max is not None
            and self.salary_min > self.salary_max
        ):
            raise ValueError("salaryMin must be <= salaryMax")
        return self


class CareerProfilePatchIn(BaseModel):
    """Все поля опциональны; isActive в модели нет (extra=forbid) — патчить только activate."""

    model_config = _model_config()

    name: str | None = Field(default=None, min_length=1, max_length=200)
    target_roles: list[TargetRole] | None = Field(default=None, alias="targetRoles")
    salary_min: int | None = Field(default=None, ge=0, alias="salaryMin")
    salary_max: int | None = Field(default=None, ge=0, alias="salaryMax")
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    locations: list[LocationItem] | None = None
    work_formats: list[Literal["remote", "hybrid", "onsite"]] | None = Field(
        default=None, alias="workFormats"
    )
    employment_types: list[Literal["full_time", "part_time", "contract", "b2b"]] | None = Field(
        default=None, alias="employmentTypes"
    )
    relocation: RelocationIn | None = None
    languages: list[LanguageItem] | None = None
    hard_filters: list[dict[str, Any]] | None = Field(default=None, alias="hardFilters")
    settings: dict[str, Any] | None = None

    @field_validator("work_formats", "employment_types")
    @classmethod
    def _no_duplicates(cls, value: list[str] | None) -> list[str] | None:
        if value is not None and len(set(value)) != len(value):
            raise ValueError("duplicate values")
        return value

    @model_validator(mode="after")
    def _salary_range(self) -> "CareerProfilePatchIn":
        if (
            self.salary_min is not None
            and self.salary_max is not None
            and self.salary_min > self.salary_max
        ):
            raise ValueError("salaryMin must be <= salaryMax")
        return self


def _filter_error(index: int, message: str) -> ValidationError:
    return ValidationError(details={"errors": [{"loc": ["hardFilters", index], "msg": message}]})


def _validate_filter_entry(index: int, entry: Any) -> None:
    if not isinstance(entry, dict):
        raise _filter_error(index, "filter must be an object")
    filter_type = entry.get("type")
    if filter_type not in (
        "work_format",
        "excluded_companies",
        "salary_min",
        "visa_sponsorship",
        "job_language",
        "max_commute",
    ):
        raise _filter_error(index, f"unknown filter type: {filter_type!r}")
    severity = entry.get("severity")
    if severity not in _SEVERITIES:
        raise _filter_error(index, f"severity must be one of {_SEVERITIES}")
    op = entry.get("op")
    allowed_ops = {
        "work_format": ("require_any", "exclude"),
        "excluded_companies": ("exclude",),
        "salary_min": (">=",),
        "visa_sponsorship": ("required",),
        "job_language": ("in", "exclude"),
        "max_commute": ("<=",),
    }
    if op not in allowed_ops[filter_type]:
        raise _filter_error(
            index,
            f"op {op!r} is not allowed for type {filter_type!r} "
            f"(allowed: {allowed_ops[filter_type]})",
        )
    values = entry.get("values")
    value = entry.get("value")
    currency = entry.get("currency")

    uses_values = filter_type in ("work_format", "excluded_companies", "job_language")
    if filter_type == "visa_sponsorship":
        if values is not None or value is not None or currency is not None:
            raise _filter_error(index, "visa_sponsorship takes no values/value/currency")
        return
    if uses_values:
        if value is not None or currency is not None:
            raise _filter_error(index, f"{filter_type} takes no value/currency")
        if not isinstance(values, list) or not values:
            raise _filter_error(index, "values must be a non-empty list")
        if filter_type == "work_format":
            if len(values) > 3 or len(set(values)) != len(values):
                raise _filter_error(index, "work_format values: 1..3 unique entries")
            if not all(item in ("remote", "hybrid", "onsite") for item in values):
                raise _filter_error(index, "work_format values ⊆ {remote, hybrid, onsite}")
        elif filter_type == "excluded_companies":
            if len(values) > 100:
                raise _filter_error(index, "excluded_companies: up to 100 entries")
            if not all(
                isinstance(item, str) and item.strip() and len(item) <= 200 for item in values
            ):
                raise _filter_error(index, "excluded_companies values: non-empty strings <= 200")
        else:  # job_language
            if len(values) > 10:
                raise _filter_error(index, "job_language: up to 10 languages")
            if not all(
                isinstance(item, str) and len(item) == 2 and item.islower() and item.isalpha()
                for item in values
            ):
                raise _filter_error(index, "job_language values: ISO-639-1 lowercase codes")
        return
    # uses_value
    if values is not None:
        raise _filter_error(index, f"{filter_type} takes no values")
    if filter_type == "salary_min":
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            raise _filter_error(index, "salary_min value must be an integer > 0")
        if currency is not None and not (
            isinstance(currency, str)
            and len(currency) == 3
            and currency.isupper()
            and currency.isalpha()
        ):
            raise _filter_error(index, "currency must be an ISO-4217 code (3 uppercase letters)")
        return
    # max_commute
    if currency is not None:
        raise _filter_error(index, "max_commute takes no currency")
    if value not in _COMMUTE_LEVELS:
        raise _filter_error(index, f"max_commute value must be one of {_COMMUTE_LEVELS}")


def validate_hard_filters(filters: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Схема DATABASE §3.2.1; нарушение -> ValidationError с loc=[\"hardFilters\", i]."""
    for index, entry in enumerate(filters):
        _validate_filter_entry(index, entry)
    return filters
