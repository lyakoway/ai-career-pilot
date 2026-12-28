"""Pydantic-DTO фактов (S2.5a): camelCase-alias в JSON, snake_case внутри (API_SPEC §1)."""

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.modules.resume_intelligence.fact_schemas import payload_to_api
from app.modules.resume_intelligence.models import ProfileFact

FactTypeApi = Literal["skill", "experience", "project", "education"]
FactStatusApi = Literal["draft", "confirmed", "rejected", "superseded"]


def _base_config() -> ConfigDict:
    return ConfigDict(populate_by_name=True)


class EvidenceItem(BaseModel):
    model_config = _base_config()

    resume_id: str | None = Field(alias="resumeId")
    section: str | None = Field(alias="section")
    quote: str = Field(alias="quote")


class FactResponse(BaseModel):
    model_config = _base_config()

    id: str = Field(alias="id")
    fact_type: FactTypeApi = Field(alias="factType")
    status: FactStatusApi = Field(alias="status")
    confidence: float | None = Field(alias="confidence")
    source: str = Field(alias="source")
    verified: bool = Field(alias="verified")
    verified_at: datetime | None = Field(alias="verifiedAt")
    valid_from: date | None = Field(alias="validFrom")
    valid_to: date | None = Field(alias="validTo")
    payload: dict[str, Any] = Field(alias="payload")
    evidence: list[EvidenceItem] = Field(alias="evidence")
    superseded_by: str | None = Field(alias="supersededBy")
    created_at: datetime = Field(alias="createdAt")
    updated_at: datetime = Field(alias="updatedAt")

    @classmethod
    def from_fact(cls, fact: ProfileFact) -> "FactResponse":
        evidence = [
            {
                "resumeId": item.get("resume_id"),
                "section": item.get("section"),
                "quote": str(item.get("quote", "")),
            }
            for item in (fact.evidence or [])
        ]
        return cls.model_validate(
            {
                "id": str(fact.id),
                "factType": fact.fact_type,
                "status": fact.status,
                "confidence": float(fact.confidence) if fact.confidence is not None else None,
                "source": fact.source,
                "verified": fact.verified,
                "verifiedAt": fact.verified_at,
                "validFrom": fact.valid_from,
                "validTo": fact.valid_to,
                "payload": payload_to_api(dict(fact.payload)),
                "evidence": evidence,
                "supersededBy": str(fact.superseded_by) if fact.superseded_by else None,
                "createdAt": fact.created_at,
                "updatedAt": fact.updated_at,
            }
        )


class FactCreateRequest(BaseModel):
    model_config = _base_config()

    fact_type: FactTypeApi = Field(alias="factType")
    payload: dict[str, Any] = Field(alias="payload")


class FactPatchRequest(BaseModel):
    model_config = _base_config()

    action: Literal["confirm", "edit", "reject"] = Field(alias="action")
    expected_updated_at: datetime = Field(alias="expectedUpdatedAt")
    payload_edits: dict[str, Any] | None = Field(default=None, alias="payloadEdits")


class FactListResponse(BaseModel):
    model_config = _base_config()

    items: list[FactResponse] = Field(alias="items")
    next_cursor: str | None = Field(alias="nextCursor")
