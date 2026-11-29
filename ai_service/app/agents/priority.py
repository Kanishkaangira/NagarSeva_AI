import math
from datetime import datetime, timezone
from typing import Protocol

from app.schemas import (
    GovtReportForRouting,
    PriorityAssessment,
    PriorityFactor,
    ReportForRouting,
    SeverityEvidence,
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
        severity_evidence: SeverityEvidence | None = None,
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
            rounded_state_score = round(state_score)
            confidence = self._priority_confidence(
                population_report,
                population_govt,
                report.id,
                location_confidence,
            )
            report_evidence = (
                severity_evidence
                if population_report.id == report.id and severity_evidence is not None
                else self._stored_severity_evidence(population_govt)
            )
            location = self._report_location(population_report, population_govt)
            assessment = PriorityAssessment(
                state_score=rounded_state_score,
                district_score=district_score,
                state_confidence=confidence,
                district_confidence=(
                    confidence if count >= 5 else confidence * 0.7
                ),
                state_explanation=self._state_explanation(
                    population_report,
                    population_govt,
                    report_evidence,
                    location,
                ),
                district_explanation=self._district_explanation(
                    population_report,
                    population_govt,
                    report_evidence,
                    location,
                ),
                state_factors=factors,
                district_rank=rank,
                district_count=count,
                severity_evidence=report_evidence,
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
        reopened = float(self._is_reopened(report, govt_report))
        values = {
            "severity": severity,
            "age": age_factor * 100,
            "reporters": reporter_factor * 100,
            "issue_risk": issue_risk * 100,
            "reopened": reopened * 100,
        }
        age_description = (
            self._age_description(age_days)
            if report.created_at is not None
            else "unknown"
        )
        reporter_count = max(govt_report.reporter_count, 0)
        explanations = {
            "severity": f"Severity was assessed at {severity:.0f}/100.",
            "age": (
                f"The report has been open for {age_description}; "
                f"its age factor is {values['age']:.1f}/100."
            ),
            "reporters": (
                f"{reporter_count} distinct reporter"
                f"{'s' if reporter_count != 1 else ''} give it a "
                f"reporter-volume factor of {values['reporters']:.1f}/100."
            ),
            "issue_risk": (
                f"The issue type has a risk factor of "
                f"{values['issue_risk']:.0f}/100."
            ),
            "reopened": (
                "The report has been reopened."
                if reopened
                else "The report has not been reopened."
            ),
        }
        factors = [
            PriorityFactor(
                factor=name,
                raw_value=values[name],
                weight=weight,
                points=values[name] * weight,
                explanation=(
                    f"{explanations[name]} After applying its "
                    f"{weight:.0%} weight, it contributes "
                    f"{values[name] * weight:.1f} points."
                ),
            )
            for name, weight in self._weights.items()
        ]
        score = sum(factor.points for factor in factors)
        return (score, factors) if details else score

    def _state_explanation(
        self,
        report: ReportForRouting,
        govt_report: GovtReportForRouting,
        severity_evidence: SeverityEvidence | None,
        location: str | None,
    ) -> str:
        return " ".join(
            self._report_context(
                report,
                govt_report,
                severity_evidence,
                location,
            )
        )

    def _district_explanation(
        self,
        report: ReportForRouting,
        govt_report: GovtReportForRouting,
        severity_evidence: SeverityEvidence | None,
        location: str | None,
    ) -> str:
        return " ".join(
            self._report_context(
                report,
                govt_report,
                severity_evidence,
                location,
            )
        )

    def _report_context(
        self,
        report: ReportForRouting,
        govt_report: GovtReportForRouting,
        severity_evidence: SeverityEvidence | None,
        location: str | None,
    ) -> list[str]:
        severity = (govt_report.severity_level or "").strip()
        issue = report.issue_type.strip().lower()
        subject = f"The {issue} report"
        if location:
            subject += f" in {location}"
        if severity:
            context = [f"{subject} has been assessed as {severity}."]
        else:
            context = [f"{subject} has a severity assessment on file."]
        context.append(self._severity_evidence_summary(severity_evidence))
        reporter_count = max(govt_report.reporter_count, 0)
        if reporter_count > 1:
            context.append("Several residents have reported the same issue.")
        elif reporter_count == 1:
            context.append("No repeat reports are linked to this issue yet.")
        risk = self._issue_risk(report.issue_type)
        if risk >= 1:
            context.append(
                f"The reported {issue} could pose a serious safety risk."
            )
        elif risk >= 0.7:
            context.append(
                f"The reported {issue} may create a safety hazard for people using the area."
            )
        age_context = self._age_overview(report.created_at)
        if age_context:
            context.append(age_context)
        if self._is_reopened(report, govt_report):
            context.append(
                "It has been reopened, indicating that further follow-up may be needed."
            )
        rationale = []
        if severity:
            rationale.append(f"its {severity} assessment")
        if reporter_count > 1:
            rationale.append("reports from several residents")
        if risk >= 0.7:
            rationale.append("the potential safety impact")
        if self._is_reopened(report, govt_report):
            rationale.append("the need for follow-up")
        if rationale:
            context.append(
                "Together, "
                + ", ".join(rationale)
                + " make this a case for prompt review."
            )
        return context

    @staticmethod
    def _severity_evidence_summary(
        evidence: SeverityEvidence | None,
    ) -> str:
        if evidence is None:
            return (
                "No photo-based description of the damage is saved, so the "
                "exact condition still needs to be verified."
            )
        if evidence.mismatch:
            return (
                "The photo and written complaint appear inconsistent; verify "
                f"them before relying on this assessment. {evidence.reason}"
            )
        if evidence.image_quality == "ok":
            return f"The photo and complaint indicate: {evidence.reason}"
        if evidence.image_quality == "unavailable":
            return (
                "No usable photo was available, so the written complaint is "
                f"the main evidence: {evidence.reason}"
            )
        return (
            f"The photo quality is {evidence.image_quality}; the written "
            f"complaint provides the main evidence: {evidence.reason}"
        )

    def _age_overview(self, created_at: datetime | None) -> str | None:
        if created_at is None:
            return None
        age_days = self._age_days(created_at)
        if age_days < 1:
            return "It was reported less than a day ago."
        days = round(age_days)
        return f"It has been open for {days} day{'s' if days != 1 else ''}."

    @staticmethod
    def _age_description(age_days: float) -> str:
        if age_days < 1:
            return "less than one day"
        days = round(age_days)
        return f"{days} day" if days == 1 else f"{days} days"

    @staticmethod
    def _stored_severity_evidence(
        govt_report: GovtReportForRouting,
    ) -> SeverityEvidence | None:
        breakdown = govt_report.priority_breakdown
        if breakdown is None:
            return None
        evidence = breakdown.get("severity_evidence")
        return SeverityEvidence.model_validate(evidence) if evidence is not None else None

    @staticmethod
    def _report_location(
        report: ReportForRouting,
        govt_report: GovtReportForRouting,
    ) -> str | None:
        location = (govt_report.location or report.location_address or "").strip()
        if not location or location.casefold().startswith("gps coordinates:"):
            return None
        return location

    @staticmethod
    def _is_reopened(
        report: ReportForRouting,
        govt_report: GovtReportForRouting,
    ) -> bool:
        return (
            (govt_report.status or "").casefold() in {"reopened", "re-opened"}
            or (report.status or "").casefold() in {"reopened", "re-opened"}
        )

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
