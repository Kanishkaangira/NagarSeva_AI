import logging
import time
from typing import Protocol

from app.schemas import (
    DepartmentOption,
    GovtReportForRouting,
    ReportForRouting,
    RoutingModelOutput,
    RoutingResponse,
)

logger = logging.getLogger(__name__)


class RoutingRepository(Protocol):
    def get_report(self, report_id: str) -> ReportForRouting | None: ...

    def get_govt_report(self, issue_id: str) -> GovtReportForRouting | None: ...

    def set_missing_district(
        self,
        issue_id: str,
        district_id: int | None,
    ) -> None: ...

    def get_department_options(self) -> list[DepartmentOption]: ...

    def get_district_name(self, district_id: int | None) -> str | None: ...

    def assign_department(
        self,
        issue_id: str,
        department_id: int,
        confidence: float,
        model_version: str,
    ) -> bool: ...


class RoutingModel(Protocol):
    def classify(
        self,
        report: ReportForRouting,
        district_name: str | None,
        departments: list[DepartmentOption],
    ) -> RoutingModelOutput: ...


class RoutingAgent:
    def __init__(
        self,
        repository: RoutingRepository,
        model: RoutingModel,
        model_version: str,
        low_confidence_threshold: float,
        govt_report_wait_attempts: int = 5,
        govt_report_wait_seconds: float = 0.5,
    ) -> None:
        self._repository = repository
        self._model = model
        self._model_version = model_version
        self._low_confidence_threshold = low_confidence_threshold
        self._govt_report_wait_attempts = govt_report_wait_attempts
        self._govt_report_wait_seconds = govt_report_wait_seconds

    def process(self, report_id: str) -> RoutingResponse:
        report = self._repository.get_report(report_id)
        if report is None:
            raise LookupError(f"UserReport {report_id} was not found")

        issue_id = report.issue_id or report.id
        if issue_id != report.id:
            return RoutingResponse(
                status="skipped_linked_report",
                report_id=report.id,
            )

        govt_report = self._wait_for_govt_report(issue_id)
        self._repository.set_missing_district(issue_id, report.district_id)
        if govt_report.department_id is not None:
            return RoutingResponse(
                status="skipped_already_assigned",
                report_id=report.id,
            )

        departments = self._repository.get_department_options()
        if not departments:
            raise RuntimeError("No active departments are available for routing")

        district_name = self._repository.get_district_name(report.district_id)
        decision = self._model.classify(report, district_name, departments)
        selected = self._find_department(decision, departments)
        if selected is None:
            raise ValueError(
                "Gemini selected a department code that is not active"
            )

        assigned = self._repository.assign_department(
            issue_id=issue_id,
            department_id=selected.id,
            confidence=decision.confidence,
            model_version=self._model_version,
        )
        if not assigned:
            latest = self._repository.get_govt_report(issue_id)
            if latest is not None and latest.department_id is not None:
                return RoutingResponse(
                    status="skipped_concurrent_assignment",
                    report_id=report.id,
                )
            raise RuntimeError("Department assignment did not update GovtReport")

        low_confidence = decision.confidence < self._low_confidence_threshold
        logger.info(
            "Routing completed report_id=%s department_code=%s "
            "confidence=%.3f low_confidence=%s model_version=%s",
            report.id,
            selected.code,
            decision.confidence,
            low_confidence,
            self._model_version,
        )
        return RoutingResponse(
            status="routed",
            report_id=report.id,
            department_code=selected.code,
            department_name=selected.name,
            confidence=decision.confidence,
            low_confidence=low_confidence,
        )

    def _wait_for_govt_report(self, issue_id: str) -> GovtReportForRouting:
        for attempt in range(self._govt_report_wait_attempts):
            govt_report = self._repository.get_govt_report(issue_id)
            if govt_report is not None:
                return govt_report
            if attempt + 1 < self._govt_report_wait_attempts:
                time.sleep(self._govt_report_wait_seconds)
        raise LookupError(f"GovtReport {issue_id} was not created in time")

    @staticmethod
    def _find_department(
        decision: RoutingModelOutput,
        departments: list[DepartmentOption],
    ) -> DepartmentOption | None:
        selected_code = decision.department_code.strip().casefold()
        return next(
            (
                department
                for department in departments
                if department.code.casefold() == selected_code
            ),
            None,
        )
