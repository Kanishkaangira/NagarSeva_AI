from typing import Protocol

from app.schemas import ReportForRouting, SeverityModelOutput


class SeverityRepository(Protocol):
    def save_severity(
        self,
        report_id: str,
        severity_score: int,
        severity_level: str,
        confidence: float,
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
        existing_score: int | None,
        category: str | None,
        image_data: list[bytes],
    ) -> SeverityModelOutput | None:
        if existing_score is not None:
            return None
        decision = self._model.assess(report, category, image_data)
        confidence = decision.confidence
        if not image_data:
            confidence = min(confidence, 0.5)
        saved = self._repository.save_severity(
            report_id=report.id,
            severity_score=decision.severity_score,
            severity_level=severity_level_for_score(decision.severity_score),
            confidence=confidence,
        )
        if not saved:
            raise RuntimeError("Could not save severity result")
        return decision
