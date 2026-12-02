"""Validated request and response contracts for the Atlas API."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

EndpointPath = Annotated[str, Field(min_length=2, max_length=512)]


class IngestRequest(BaseModel):
    """Select one or more paths on the configured upstream REST service."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    endpoints: list[EndpointPath] = Field(
        default_factory=lambda: ["/tickets"],
        min_length=1,
        max_length=20,
        description="Paths on ATLAS_API_BASE_URL to ingest.",
    )
    max_reject_rate: float | None = Field(default=None, ge=0, le=1)

    @field_validator("endpoints")
    @classmethod
    def validate_endpoints(cls, endpoints: list[str]) -> list[str]:
        for endpoint in endpoints:
            if (
                not endpoint.startswith("/")
                or endpoint.startswith("//")
                or "\\" in endpoint
                or "?" in endpoint
                or "#" in endpoint
                or any(part in {".", ".."} for part in endpoint.split("/"))
            ):
                raise ValueError(
                    "endpoints must be absolute paths on the configured upstream"
                )
        return endpoints


class HealthResponse(BaseModel):
    status: Literal["ok"]


class CorpusDocumentResponse(BaseModel):
    id: str
    source: Literal["markdown", "csv", "api"]
    kind: Literal["document", "ticket"]
    title: str
    text: str
    created_at: str | None
    metadata: dict[str, str]


class RejectedRecordResponse(BaseModel):
    source: str
    record_id: str | None
    reason: str


class IngestResponse(BaseModel):
    records_stored: int
    rejected: list[RejectedRecordResponse]
    duplicate_ids: int
    reject_rate: float
    complete: bool
    retries: int
    failed_pages: dict[str, int | str]
    quality_gate_passed: bool


class DocumentListResponse(BaseModel):
    items: list[CorpusDocumentResponse]
    total: int
    limit: int
    offset: int


__all__ = [
    "CorpusDocumentResponse",
    "DocumentListResponse",
    "HealthResponse",
    "IngestRequest",
    "IngestResponse",
    "RejectedRecordResponse",
]
