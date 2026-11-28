import math
from datetime import datetime, timezone
from typing import Protocol

from app.schemas import (
    GovtReportForRouting,
    PriorityAssessment,
    PriorityFactor,
    ReportForRouting,
)


class PriorityRepository(Protocol):
    def get_priority_population(
        self,
        department_id: int,
        district_id: int,
    ) -> list[tuple[ReportForRouting, GovtReportForRouting]]: ...

    def save_priority(
        self,
        report_id: str,
        assessment: PriorityAssessment,
        model_version: str,
    ) -> bool: ...


class PriorityAgent:
    def __init__(
        self,
        repository: PriorityRepository,
        model_version: str,
        age_horizon_days: int = 90,
        weights: dict[str, float] | None = None,
    ) -> None:
        self._repository = repository
        self._model_version = model_version
        self._age_horizon_days = age_horizon_days
        self._weights = weights or {
            "severity": 0.55,
            "age": 0.20,
            "reporters": 0.15,
            "issue_risk": 0.05,
            "reopened": 0.05,
        }
        if abs(sum(self._weights.values()) - 1.0) > 0.0001:
            raise ValueError("Priority weights must add up to 1.0")

    def process(
        self,
        report: ReportForRouting,
        govt_report: GovtReportForRouting,
        location_confidence: float | None,
    ) -> PriorityAssessment | None:
        if govt_report.department_id is None or govt_report.district_id is None:
            return None
        if govt_report.severity_score is None:
            return None

        population = self._repository.get_priority_population(
            department_id=govt_report.department_id,
            district_id=govt_report.district_id,
        )
        if not any(item[0].id == report.id for item in population):
            population.append((report, govt_report))
        state_scores = {
            population_report.id: self._state_score(
                population_report,
                population_govt,
            )
            for population_report, population_govt in population
            if population_govt.severity_score is not None
        }
        state_scores.setdefault(report.id, self._state_score(report, govt_report))

        ordered_ids = sorted(
            state_scores,
            key=lambda report_id: (-state_scores[report_id], report_id),
        )
        ranks = {
            report_id: position
            for position, report_id in enumerate(ordered_ids, start=1)
        }
        count = len(ordered_ids)
        assessments: dict[str, PriorityAssessment] = {}
        for population_report, population_govt in population:
            if population_report.id not in state_scores:
                continue
            rank = ranks[population_report.id]
            district_score = round(100 * (count - rank + 1) / count)
            state_score, factors = self._state_score(
                population_report,
                population_govt,
                details=True,
            )
            confidence = self._priority_confidence(
                population_report,
                population_govt,
                report.id,
                location_confidence,
            )
            assessment = PriorityAssessment(
                state_score=round(state_score),
                district_score=district_score,
                state_confidence=confidence,
                district_confidence=(
                    confidence if count >= 5 else confidence * 0.7
                ),
                state_factors=factors,
                district_rank=rank,
                district_count=count,
            )
            if not self._repository.save_priority(
                report_id=population_report.id,
                assessment=assessment,
                model_version=self._model_version,
            ):
                raise RuntimeError(
                    f"Could not save priority result for {population_report.id}"
                )
            assessments[population_report.id] = assessment
        return assessments.get(report.id)

    def _priority_confidence(
        self,
        report: ReportForRouting,
        govt_report: GovtReportForRouting,
        current_report_id: str,
        current_location_confidence: float | None,
    ) -> float:
        if govt_report.priority_confidence_state is not None and (
            report.id != current_report_id
            or current_location_confidence is None
        ):
            return govt_report.priority_confidence_state
        location_confidence = (
            current_location_confidence
            if report.id == current_report_id
            and current_location_confidence is not None
            else 0.1
        )
        return self._confidence(
            govt_report.severity_confidence,
            govt_report.department_confidence,
            location_confidence,
            report.created_at is not None,
        )

    def _state_score(
        self,
        report: ReportForRouting,
        govt_report: GovtReportForRouting,
        details: bool = False,
    ) -> float | tuple[float, list[PriorityFactor]]:
        severity = float(govt_report.severity_score or 0)
        age_days = self._age_days(report.created_at)
        age_factor = min(age_days / self._age_horizon_days, 1.0)
        reporter_factor = min(
            math.log1p(max(govt_report.reporter_count, 0)) / math.log1p(20),
            1.0,
        )
        issue_risk = self._issue_risk(report.issue_type)
        reopened = float(
            (govt_report.status or "").casefold() in {"reopened", "re-opened"}
            or (report.status or "").casefold() in {"reopened", "re-opened"}
        )
        values = {
            "severity": severity,
            "age": age_factor * 100,
            "reporters": reporter_factor * 100,
            "issue_risk": issue_risk * 100,
            "reopened": reopened * 100,
        }
        factors = [
            PriorityFactor(
                factor=name,
                raw_value=values[name],
                weight=weight,
                points=values[name] * weight,
                explanation=(
                    f"{name.replace('_', ' ').capitalize()} contributes "
                    f"{values[name] * weight:.1f} points."
                ),
            )
            for name, weight in self._weights.items()
        ]
        score = sum(factor.points for factor in factors)
        return (score, factors) if details else score

    def _age_days(self, created_at: datetime | None) -> float:
        if created_at is None:
            return 0
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)
        return max((datetime.now(timezone.utc) - created_at).total_seconds() / 86400, 0)

    @staticmethod
    def _issue_risk(issue_type: str) -> float:
        normalized = issue_type.casefold()
        if any(term in normalized for term in ("electric", "live wire", "bridge", "collapse")):
            return 1.0
        if any(term in normalized for term in ("sewage", "water leak", "pothole", "road")):
            return 0.7
        return 0.5

    @staticmethod
    def _confidence(
        severity_confidence: float | None,
        department_confidence: float | None,
        location_confidence: float,
        has_created_at: bool,
    ) -> float:
        available = [
            value
            for value in (
                severity_confidence,
                department_confidence,
                location_confidence,
            )
            if value is not None
        ]
        if not available:
            return 0.1
        result = sum(available) / len(available)
        if not has_created_at:
            result *= 0.75
        return round(max(0, min(result, 1)), 4)
