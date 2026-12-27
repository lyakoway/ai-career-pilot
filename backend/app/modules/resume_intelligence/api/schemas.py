"""Pydantic-DTO resume_intelligence: camelCase-alias в JSON, snake_case внутри (API_SPEC §1)."""

from datetime import datetime
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:
    from app.modules.resume_intelligence.models import Resume

ResumeStatus = Literal["uploaded", "parsing", "parsed", "failed"]


def _base_config() -> ConfigDict:
    return ConfigDict(populate_by_name=True)


class ParseErrorSchema(BaseModel):
    model_config = _base_config()

    code: str = Field(alias="code")
    message: str = Field(alias="message")
    retried: bool = Field(alias="retried")


class ResumeResponse(BaseModel):
    model_config = _base_config()

    id: str = Field(alias="id")
    status: ResumeStatus = Field(alias="status")
    filename: str = Field(alias="filename")
    content_type: str = Field(alias="contentType")
    size_bytes: int = Field(alias="sizeBytes")
    language: str | None = Field(alias="language")
    parse_error: ParseErrorSchema | None = Field(alias="parseError")
    created_at: datetime = Field(alias="createdAt")
    updated_at: datetime = Field(alias="updatedAt")

    @classmethod
    def from_resume(cls, resume: "Resume") -> "ResumeResponse":
        error = resume.parse_error or None
        return cls.model_validate(
            {
                "id": str(resume.id),
                "status": resume.status,
                "filename": resume.filename or "resume",
                "content_type": resume.mime_type or "application/octet-stream",
                "size_bytes": resume.size_bytes or 0,
                "language": resume.language,
                "parse_error": error,
                "created_at": resume.created_at,
                "updated_at": resume.updated_at,
            }
        )


class FactsSummary(BaseModel):
    model_config = _base_config()

    total: int = Field(alias="total")
    draft: int = Field(alias="draft")
    confirmed: int = Field(alias="confirmed")
    rejected: int = Field(alias="rejected")
    by_type: dict[str, int] = Field(alias="byType")


class ResumeDetail(ResumeResponse):
    model_config = _base_config()

    facts_summary: FactsSummary = Field(alias="factsSummary")


class ResumeListResponse(BaseModel):
    model_config = _base_config()

    items: list[ResumeResponse] = Field(alias="items")
    next_cursor: str | None = Field(alias="nextCursor")


class ResumeFileResponse(BaseModel):
    model_config = _base_config()

    download_url: str = Field(alias="downloadUrl")
    expires_in: int = Field(alias="expiresIn")
    filename: str = Field(alias="filename")
    content_type: str = Field(alias="contentType")
