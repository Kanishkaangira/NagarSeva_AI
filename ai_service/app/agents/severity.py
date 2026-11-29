from dataclasses import dataclass
from typing import Protocol

from app.schemas import ReportForRouting, SeverityEvidence, SeverityModelOutput


@dataclass(frozen=True)
class SeverityAgentResult:
    assessment: SeverityModelOutput
    score_saved: bool


class SeverityRepository(Protocol):
    def save_severity(
        self,
        report_id: str,
        severity_score: int,
        severity_level: str,
        confidence: float,
        reason: str,
        mismatch: bool,
        image_quality: str,
    ) -> bool: ...


class SeverityModel(Protocol):
    def assess(
        self,
        report: ReportForRouting,
        category: str | None,
        image_data: list[bytes],
    ) -> SeverityModelOutput: ...


def severity_level_for_score(score: int) -> str:
    if not 1 <= score <= 100:
        raise ValueError("Severity score must be between 1 and 100")
    if score <= 20:
        return "Low"
    if score <= 40:
        return "Moderate"
    if score <= 60:
        return "High"
    if score <= 80:
        return "Very High"
    return "Critical"


class SeverityAgent:
    def __init__(
        self,
        repository: SeverityRepository,
        model: SeverityModel,
    ) -> None:
        self._repository = repository
        self._model = model

    def process(
        self,
        report: ReportForRouting,
        existing_confidence: float | None,
        category: str | None,
        image_data: list[bytes],
        existing_evidence: SeverityEvidence | None = None,
    ) -> SeverityAgentResult | None:
        if existing_confidence is not None and existing_evidence is not None:
            return None
        decision = self._model.assess(report, category, image_data)
        if existing_confidence is not None:
            return SeverityAgentResult(assessment=decision, score_saved=False)
        confidence = decision.confidence
        if not image_data:
            confidence = min(confidence, 0.5)
        saved = self._repository.save_severity(
            report_id=report.id,
            severity_score=decision.severity_score,
            severity_level=severity_level_for_score(decision.severity_score),
            confidence=confidence,
            reason=decision.reason,
            mismatch=decision.mismatch,
            image_quality=decision.image_quality,
        )
        if not saved:
            raise RuntimeError("Could not save severity result")
        return SeverityAgentResult(assessment=decision, score_saved=True)
