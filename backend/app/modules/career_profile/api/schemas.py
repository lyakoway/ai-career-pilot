"""Pydantic-DTO career_profile: camelCase-alias в JSON, snake_case внутри (API_SPEC §2.3)."""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.modules.career_profile.schemas import CareerProfileCreateIn, CareerProfilePatchIn


def _base_config() -> ConfigDict:
    return ConfigDict(populate_by_name=True)


class CareerProfileCreate(CareerProfileCreateIn):
    """Тело POST: схема полей DATABASE §3.2 (валидация наследуется)."""


class CareerProfilePatch(CareerProfilePatchIn):
    """Тело PATCH: только переданные поля; isActive нет в схеме (extra=forbid → 422)."""


class CareerProfileResponse(BaseModel):
    model_config = _base_config()

    id: str = Field(alias="id")
    name: str = Field(alias="name")
    is_active: bool = Field(alias="isActive")
    version: int = Field(alias="version")
    target_roles: list[dict[str, Any]] = Field(alias="targetRoles")
    salary_min: int | None = Field(alias="salaryMin")
    salary_max: int | None = Field(alias="salaryMax")
    currency: str | None = Field(alias="currency")
    locations: list[dict[str, Any]] = Field(alias="locations")
    work_formats: list[str] = Field(alias="workFormats")
    employment_types: list[str] = Field(alias="employmentTypes")
    relocation: dict[str, Any] = Field(alias="relocation")
    languages: list[dict[str, Any]] = Field(alias="languages")
    hard_filters: list[dict[str, Any]] = Field(alias="hardFilters")
    settings: dict[str, Any] = Field(alias="settings")
    activated_at: datetime | None = Field(alias="activatedAt")
    created_at: datetime = Field(alias="createdAt")
    updated_at: datetime = Field(alias="updatedAt")

    @classmethod
    def from_profile(cls, profile: Any) -> "CareerProfileResponse":
        """profile — ORM-модель career_profile (внутри своего модуля)."""
        return cls.model_validate(
            {
                "id": str(profile.id),
                "name": profile.name,
                "isActive": profile.is_active,
                "version": profile.version,
                "targetRoles": profile.target_roles or [],
                "salaryMin": profile.salary_min,
                "salaryMax": profile.salary_max,
                "currency": profile.currency,
                "locations": profile.locations or [],
                "workFormats": profile.work_formats or [],
                "employmentTypes": profile.employment_types or [],
                "relocation": profile.relocation or {"willing": False, "regions": []},
                "languages": profile.languages or [],
                "hardFilters": profile.hard_filters or [],
                "settings": profile.settings or {},
                "activatedAt": profile.activated_at,
                "createdAt": profile.created_at,
                "updatedAt": profile.updated_at,
            }
        )


class CareerProfileListResponse(BaseModel):
    model_config = _base_config()

    items: list[CareerProfileResponse] = Field(alias="items")
    next_cursor: str | None = Field(default=None, alias="nextCursor")
