import logging
import time
from typing import Callable, TypeVar

from google.genai.errors import APIError as GeminiAPIError
from httpx import HTTPError
from postgrest.exceptions import APIError as PostgrestAPIError

from app.agents.duplicate import DuplicateAgent
from app.agents.location import LocationAgent
from app.agents.priority import PriorityAgent
from app.agents.routing import RoutingAgent
from app.agents.severity import SeverityAgent, SeverityAgentResult
from app.config import Settings
from app.db import SupabaseRepository
from app.schemas import (
    DuplicateModelOutput,
    GovtReportForRouting,
    LocationAssessment,
    PipelineResponse,
    PriorityAssessment,
    ReportForRouting,
    RoutingResponse,
    SeverityEvidence,
    SeverityModelOutput,
)

logger = logging.getLogger(__name__)
_T = TypeVar("_T")
_STAGE_ERRORS = (
    GeminiAPIError,
    HTTPError,
    LookupError,
    PostgrestAPIError,
    RuntimeError,
    ValueError,
)


class ReportPipeline:
    def __init__(
        self,
        repository: SupabaseRepository,
        settings: Settings,
        location_agent: LocationAgent,
        routing_agent: RoutingAgent,
        duplicate_agent: DuplicateAgent,
        severity_agent: SeverityAgent,
        priority_agent: PriorityAgent,
    ) -> None:
        self._repository = repository
        self._settings = settings
        self._location_agent = location_agent
        self._routing_agent = routing_agent
        self._duplicate_agent = duplicate_agent
        self._severity_agent = severity_agent
        self._priority_agent = priority_agent

    def process(self, report_id: str) -> PipelineResponse:
        report = self._repository.get_report(report_id)
        if report is None:
            raise LookupError(f"UserReport {report_id} was not found")

        if report.issue_id and report.issue_id != report.id:
            return self._process_linked_report(report)

        govt_report = self._wait_for_govt_report(report.id)
        if report.issue_id is None:
            self._repository.set_missing_issue_id(report.id)
            report = self._repository.get_report(report.id) or report
            if report.issue_id is None:
                raise RuntimeError(
                    f"Could not establish canonical issue link for {report.id}"
                )
            if report.issue_id != report.id:
                return self._process_linked_report(report)

        failed = False
        results: dict[str, dict[str, object]] = {}
        _, results["routing"], had_error = self._run_stage(
            "routing",
            lambda: self._routing_agent.process(report.id),
            self._routing_result,
        )
        failed = failed or had_error

        report = self._repository.get_report(report.id) or report
        image_data = self._repository.download_report_images(
            report_id=report.id,
            image_urls=report.image_urls,
            limit=self._settings.max_images,
        )
        location, results["location"], had_error = self._run_stage(
            "location",
            lambda: self._location_agent.assess(report, image_data),
            self._location_result,
        )
        failed = failed or had_error
        if location is None:
            location = LocationAssessment(
                latitude=report.latitude,
                longitude=report.longitude,
                confidence=0.1,
                flags=["location_agent_failed"],
            )
        self._repository.update_missing_location(
            report.id,
            location.latitude,
            location.longitude,
        )
        if location.location:
            self._repository.update_missing_location_text(
                report.id,
                location.location,
            )

        report = self._repository.get_report(report.id) or report
        govt_report = self._repository.get_govt_report(report.id) or govt_report
        if govt_report.department_id is None:
            duplicate = None
            results["duplicate"] = {"status": "skipped_missing_department"}
        elif location.latitude is None or location.longitude is None:
            duplicate = None
            results["duplicate"] = {"status": "skipped_missing_location"}
        else:
            duplicate, results["duplicate"], had_error = self._run_stage(
                "duplicate",
                lambda: self._duplicate_agent.process(
                    report=report,
                    department_id=govt_report.department_id,
                    latitude=location.latitude,
                    longitude=location.longitude,
                ),
                self._duplicate_result,
            )
            failed = failed or had_error

        if self._was_linked(duplicate):
            results["severity"] = {"status": "skipped_duplicate"}
            priority_failed = self._process_master_priority(
                duplicate.candidate_report_id,
                results,
            )
            failed = failed or priority_failed
        else:
            report = self._repository.get_report(report.id) or report
            govt_report = self._repository.get_govt_report(report.id) or govt_report
            severity_result, results["severity"], had_error = self._run_stage(
                "severity",
                lambda: self._severity_agent.process(
                    report=report,
                    existing_confidence=govt_report.severity_confidence,
                    existing_evidence=self._stored_severity_evidence(govt_report),
                    category=report.issue_type,
                    image_data=image_data,
                ),
                self._severity_result,
            )
            failed = failed or had_error
            priority_failed = self._process_priority(
                report,
                location.confidence,
                results,
                (
                    severity_result.assessment
                    if severity_result is not None
                    else None
                ),
            )
            failed = failed or priority_failed

        return PipelineResponse(
            report_id=report_id,
            status="partial_failure" if failed else "completed",
            agents=results,
        )

    def _process_linked_report(self, report: ReportForRouting) -> PipelineResponse:
        results: dict[str, dict[str, object]] = {
            "location": {"status": "skipped_linked_report"},
            "routing": {"status": "skipped_linked_report"},
            "duplicate": {"status": "already_linked"},
            "severity": {"status": "skipped_linked_report"},
        }
        failed = self._process_master_priority(
            report.issue_id,
            results=results,
        )
        return PipelineResponse(
            report_id=report.id,
            status="partial_failure" if failed else "completed",
            agents=results,
        )

    def _process_master_priority(
        self,
        issue_id: str | None,
        results: dict[str, dict[str, object]],
    ) -> bool:
        if issue_id is None:
            results["priority"] = {"status": "skipped_missing_master"}
            return False
        report = self._repository.get_report(issue_id)
        if report is None:
            results["priority"] = {"status": "skipped_missing_master"}
            return False
        return self._process_priority(report, None, results)

    def _process_priority(
        self,
        report: ReportForRouting,
        location_confidence: float | None,
        results: dict[str, dict[str, object]],
        severity_result: SeverityModelOutput | None = None,
    ) -> bool:
        govt_report = self._repository.get_govt_report(report.id)
        if govt_report is None:
            results["priority"] = {"status": "skipped_missing_govt_report"}
            return False
        _, results["priority"], failed = self._run_stage(
            "priority",
            lambda: self._priority_agent.process(
                report=report,
                govt_report=govt_report,
                location_confidence=location_confidence,
                severity_evidence=(
                    SeverityEvidence.model_validate(severity_result)
                    if severity_result is not None
                    else None
                ),
            ),
            self._priority_result,
        )
        return failed

    def _wait_for_govt_report(self, issue_id: str) -> GovtReportForRouting:
        for attempt in range(self._settings.govt_report_wait_attempts):
            govt_report = self._repository.get_govt_report(issue_id)
            if govt_report is not None:
                return govt_report
            if attempt + 1 < self._settings.govt_report_wait_attempts:
                time.sleep(self._settings.govt_report_wait_seconds)
        raise LookupError(f"GovtReport {issue_id} was not created in time")

    def _run_stage(
        self,
        stage_name: str,
        operation: Callable[[], _T | None],
        serializer: Callable[[_T | None], dict[str, object]],
    ) -> tuple[_T | None, dict[str, object], bool]:
        try:
            result = operation()
            return result, serializer(result), False
        except _STAGE_ERRORS as exc:
            logger.error(
                "AI stage failed report_id stage=%s error_type=%s",
                stage_name,
                type(exc).__name__,
            )
            return None, {"status": "failed", "error_type": type(exc).__name__}, True

    def _was_linked(self, decision: DuplicateModelOutput | None) -> bool:
        return bool(
            decision
            and decision.same_issue
            and decision.confidence >= self._settings.duplicate_threshold
            and decision.candidate_report_id
        )

    @staticmethod
    def _location_result(
        result: LocationAssessment | None,
    ) -> dict[str, object]:
        if result is None:
            return {"status": "failed"}
        return {
            "status": "completed",
            "confidence": result.confidence,
            "mismatch": result.mismatch,
            "mismatch_meters": result.mismatch_meters,
            "flags": result.flags,
        }

    @staticmethod
    def _routing_result(
        result: RoutingResponse | None,
    ) -> dict[str, object]:
        if result is None:
            return {"status": "failed"}
        return result.model_dump(exclude_none=True)

    def _duplicate_result(
        self,
        result: DuplicateModelOutput | None,
    ) -> dict[str, object]:
        if result is None:
            return {"status": "no_candidate"}
        if (
            result.same_issue
            and result.confidence < self._settings.duplicate_threshold
        ):
            result_status = "ambiguous_not_merged"
        else:
            result_status = "linked" if result.same_issue else "not_duplicate"
        return {
            "status": result_status,
            "candidate_report_id": result.candidate_report_id,
            "confidence": result.confidence,
        }

    @staticmethod
    def _severity_result(
        result: SeverityAgentResult | None,
    ) -> dict[str, object]:
        if result is None:
            return {"status": "skipped_existing_ai_assessment"}
        assessment = result.assessment
        return {
            "status": "completed" if result.score_saved else "evidence_refreshed",
            **(
                {
                    "severity_score": assessment.severity_score,
                    "confidence": assessment.confidence,
                }
                if result.score_saved
                else {}
            ),
            "mismatch": assessment.mismatch,
            "image_quality": assessment.image_quality,
        }

    @staticmethod
    def _stored_severity_evidence(
        govt_report: GovtReportForRouting,
    ) -> SeverityEvidence | None:
        if govt_report.priority_breakdown is None:
            return None
        evidence = govt_report.priority_breakdown.get("severity_evidence")
        return SeverityEvidence.model_validate(evidence) if evidence is not None else None

    @staticmethod
    def _priority_result(
        result: PriorityAssessment | None,
    ) -> dict[str, object]:
        if result is None:
            return {"status": "skipped"}
        return {
            "status": "completed",
            "state_score": result.state_score,
            "district_score": result.district_score,
            "state_confidence": result.state_confidence,
            "district_confidence": result.district_confidence,
        }
