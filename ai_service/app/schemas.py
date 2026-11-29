from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class DepartmentOption(BaseModel):
    id: int
    code: str
    name: str
    is_external: bool


class RoutingModelOutput(BaseModel):
    category: str = Field(min_length=1, max_length=80)
    department_code: str = Field(min_length=1, max_length=40)
    confidence: float = Field(ge=0, le=1)
    reason: str = Field(min_length=1, max_length=500)


class ReportForRouting(BaseModel):
    id: str
    issue_type: str = Field(alias="Issue Type")
    description: str = Field(alias="Description")
    more_detail: str | None = Field(default=None, alias="MoreDetail")
    district_id: int | None = None
    location_address: str | None = None
    issue_id: str | None = None
    image_urls: list[str] = Field(default_factory=list)
    latitude: float | None = None
    longitude: float | None = None
    created_at: datetime | None = None
    status: str | None = None

    model_config = ConfigDict(populate_by_name=True)


class GovtReportForRouting(BaseModel):
    report_id: str
    department_id: int | None = None
    department_confidence: float | None = None
    department_model_version: str | None = None
    district_id: int | None = None
    latitude: float | None = None
    longitude: float | None = None
    location: str | None = None
    status: str | None = None
    reporter_count: int = 0
    severity_score: int | None = None
    severity_level: str | None = None
    severity_confidence: float | None = None
    priority_breakdown: dict[str, Any] | None = None
    priority_score_state: int | None = None
    priority_score_district: int | None = None
    priority_confidence_state: float | None = None
    priority_confidence_district: float | None = None
    priority_model_version_state: str | None = None
    priority_model_version_district: str | None = None
    priority_calculated_at: datetime | None = None


class DuplicateCandidate(BaseModel):
    report_id: str
    issue_type: str
    description: str
    more_detail: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    created_at: datetime


class DuplicateModelOutput(BaseModel):
    same_issue: bool
    candidate_report_id: str | None = None
    confidence: float = Field(ge=0, le=1)
    reason: str = Field(min_length=1, max_length=500)


class SeverityEvidence(BaseModel):
    reason: str = Field(min_length=1, max_length=500)
    mismatch: bool
    image_quality: str = Field(pattern="^(ok|blurry|dark|irrelevant|unavailable)$")


class SeverityModelOutput(SeverityEvidence):
    severity_score: int = Field(ge=1, le=100)
    confidence: float = Field(ge=0, le=1)


class LocationModelOutput(BaseModel):
    location_text: str = Field(max_length=250)
    latitude: str = Field(max_length=40)
    longitude: str = Field(max_length=40)
    confidence: float = Field(ge=0, le=1)


class LocationAssessment(BaseModel):
    latitude: float | None = None
    longitude: float | None = None
    location: str | None = Field(default=None, max_length=250)
    exif_present: bool = False
    mismatch: bool = False
    mismatch_meters: float | None = None
    confidence: float = Field(ge=0, le=1)
    flags: list[str] = Field(default_factory=list)


class PriorityFactor(BaseModel):
    factor: str
    raw_value: float
    weight: float
    points: float
    explanation: str


class PriorityAssessment(BaseModel):
    state_score: int = Field(ge=0, le=100)
    district_score: int = Field(ge=0, le=100)
    state_confidence: float = Field(ge=0, le=1)
    district_confidence: float = Field(ge=0, le=1)
    state_explanation: str
    district_explanation: str
    state_factors: list[PriorityFactor]
    district_rank: int
    district_count: int
    severity_evidence: SeverityEvidence | None = None


class RoutingResponse(BaseModel):
    status: str
    report_id: str
    department_code: str | None = None
    department_name: str | None = None
    confidence: float | None = None
    low_confidence: bool = False


class PipelineResponse(BaseModel):
    report_id: str
    status: str
    agents: dict[str, dict[str, Any]]
