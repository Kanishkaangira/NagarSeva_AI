from typing import Protocol

from app.agents.location import distance_meters
from app.schemas import (
    DuplicateCandidate,
    DuplicateModelOutput,
    ReportForRouting,
)


class DuplicateRepository(Protocol):
    def get_duplicate_candidates(
        self,
        report: ReportForRouting,
        department_id: int,
        window_days: int,
        limit: int,
    ) -> list[DuplicateCandidate]: ...

    def link_duplicate(self, report_id: str, master_issue_id: str) -> bool: ...


class DuplicateModel(Protocol):
    def compare(
        self,
        report: ReportForRouting,
        candidates: list[DuplicateCandidate],
    ) -> DuplicateModelOutput: ...


class DuplicateAgent:
    def __init__(
        self,
        repository: DuplicateRepository,
        model: DuplicateModel,
        radius_meters: float = 50,
        window_days: int = 90,
        confidence_threshold: float = 0.90,
        max_candidates: int = 250,
    ) -> None:
        self._repository = repository
        self._model = model
        self._radius_meters = radius_meters
        self._window_days = window_days
        self._confidence_threshold = confidence_threshold
        self._max_candidates = max_candidates

    def process(
        self,
        report: ReportForRouting,
        department_id: int | None,
        latitude: float | None,
        longitude: float | None,
    ) -> DuplicateModelOutput | None:
        if department_id is None or latitude is None or longitude is None:
            return None

        candidates = self._repository.get_duplicate_candidates(
            report=report,
            department_id=department_id,
            window_days=self._window_days,
            limit=self._max_candidates,
        )
        nearby_candidates = [
            candidate
            for candidate in candidates
            if candidate.report_id != report.id
            and candidate.latitude is not None
            and candidate.longitude is not None
            and distance_meters(
                latitude,
                longitude,
                candidate.latitude,
                candidate.longitude,
            )
            <= self._radius_meters
        ]
        if not nearby_candidates:
            return None

        nearest = sorted(
            nearby_candidates,
            key=lambda candidate: distance_meters(
                latitude,
                longitude,
                candidate.latitude,
                candidate.longitude,
            ),
        )[:5]
        decision = self._model.compare(report, nearest)
        if not decision.same_issue:
            return decision
        if decision.candidate_report_id not in {
            candidate.report_id for candidate in nearest
        }:
            raise ValueError("Duplicate model returned an unknown candidate")
        if decision.confidence < self._confidence_threshold:
            return decision

        linked = self._repository.link_duplicate(
            report_id=report.id,
            master_issue_id=decision.candidate_report_id,
        )
        if not linked:
            raise RuntimeError("Could not link duplicate report to its master")
        return decision
