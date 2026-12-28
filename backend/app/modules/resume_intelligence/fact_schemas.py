"""Payload-валидация фактов для API (S2.5a): camelCase-вход, snake_case-хранение.

Серверные поля (skill_id/category по справочнику, company_norm) вычисляются здесь
и в payloadEdits не приходят (extra="forbid"); переиспользуется справочник analyzer
и company_norm (K-3) — факты из LLM-пути и ручные валидируются одинаково.
"""

from typing import Any, Literal

import pydantic
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.errors import ValidationError
from app.modules.resume_intelligence.analyzer.normalize import company_norm
from app.modules.resume_intelligence.analyzer.skills import SkillCatalog

__all__ = ["FactType", "payload_to_api", "validate_fact_payload"]

FactType = Literal["skill", "experience", "project", "education"]

_MONTH_RE = r"^\d{4}-(?:0[1-9]|1[0-2])$"  # «YYYY-MM» или null
_YEAR_RE = r"^\d{4}$"  # «YYYY» или null


def _model_config() -> ConfigDict:
    return ConfigDict(extra="forbid", populate_by_name=True)


class SkillPayloadApi(BaseModel):
    model_config = _model_config()

    skill: str = Field(min_length=1, max_length=200)
    skill_id: str | None = Field(default=None, alias="skillId")
    category: str | None = None
    level: Literal["beginner", "intermediate", "advanced", "expert"] | None = None
    context: str | None = None


class ExperiencePayloadApi(BaseModel):
    model_config = _model_config()

    company: str = Field(min_length=1, max_length=200)
    title: str = Field(min_length=1, max_length=200)
    start: str | None = Field(default=None, pattern=_MONTH_RE)
    end: str | None = Field(default=None, pattern=_MONTH_RE)
    employment: (
        Literal["full_time", "part_time", "contract", "b2b", "internship", "freelance"] | None
    ) = None


class ProjectPayloadApi(BaseModel):
    model_config = _model_config()

    name: str = Field(min_length=1, max_length=300)
    role: str | None = Field(default=None, max_length=200)
    highlights: list[str] = Field(default_factory=list, max_length=20)
    stack: list[str] = Field(default_factory=list, max_length=30)

    @field_validator("highlights", "stack")
    @classmethod
    def _items_are_short_strings(cls, value: list[str]) -> list[str]:
        for item in value:
            if not item or len(item) > 300:
                raise ValueError("list items must be non-empty strings of <= 300 chars")
        return value


class EducationPayloadApi(BaseModel):
    model_config = _model_config()

    institution: str = Field(min_length=1, max_length=200)
    program: str | None = Field(default=None, max_length=200)
    start: str | None = Field(default=None, pattern=_YEAR_RE)
    end: str | None = Field(default=None, pattern=_YEAR_RE)


_MODELS: dict[str, type[BaseModel]] = {
    "skill": SkillPayloadApi,
    "experience": ExperiencePayloadApi,
    "project": ProjectPayloadApi,
    "education": EducationPayloadApi,
}

# Серверные поля хранения, которых нет в API-модели (extra="forbid").
_SERVER_ONLY_FIELDS = ("company_norm",)


def payload_to_api(stored: dict[str, Any]) -> dict[str, Any]:
    """Хранимый snake_case-payload -> API-форма (camelCase, без server-only полей)."""
    shape = {key: value for key, value in stored.items() if key not in _SERVER_ONLY_FIELDS}
    if "skill_id" in shape:
        shape["skillId"] = shape.pop("skill_id")
    return shape


def validate_fact_payload(
    fact_type: str,
    payload_api: dict[str, Any],
    catalog: SkillCatalog | None = None,
) -> dict[str, Any]:
    """camelCase-payload API -> внутренний snake_case-словарь; невалидное -> 422.

    Сервер пересчитывает: skill_id/category (по справочнику, если переданные не
    совпали) и company_norm — клиентские значения этих полей не доверенные.
    """
    model_class = _MODELS.get(fact_type)
    if model_class is None:
        raise ValueError(f"unknown fact_type: {fact_type}")
    try:
        model = model_class.model_validate(payload_api)
    except pydantic.ValidationError as exc:
        raise ValidationError(
            details={
                "errors": [
                    {"loc": list(error["loc"]), "msg": error["msg"]} for error in exc.errors()
                ]
            }
        ) from exc
    data: dict[str, Any] = model.model_dump(by_alias=False)
    if isinstance(model, SkillPayloadApi):
        ref = catalog.lookup(model.skill) if catalog is not None else None
        client_id_matches = (
            model.skill_id is not None and ref is not None and model.skill_id == ref.skill_id
        )
        data["skill_id"] = (
            model.skill_id if client_id_matches else (ref.skill_id if ref is not None else None)
        )
        data["category"] = ref.category if ref is not None else model.category
    if isinstance(model, ExperiencePayloadApi):
        data["company_norm"] = company_norm(model.company)
    return data
