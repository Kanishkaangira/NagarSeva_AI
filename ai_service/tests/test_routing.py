import pytest

from app.agents.routing import RoutingAgent
from app.schemas import (
    DepartmentOption,
    GovtReportForRouting,
    ReportForRouting,
    RoutingModelOutput,
)


class FakeRepository:
    def __init__(
        self,
        department_id: int | None = None,
        issue_id: str = "report-1",
    ) -> None:
        self.report = ReportForRouting(
            id="report-1",
            **{
                "Issue Type": "Road damage",
                "Description": "Large pothole on the road",
                "district_id": 1,
                "issue_id": issue_id,
            },
        )
        self.govt_report = GovtReportForRouting(
            report_id="report-1",
            department_id=department_id,
        )
        self.departments = [
            DepartmentOption(
                id=3,
                code="PWD_BR",
                name="Public Works Department",
                is_external=False,
            ),
            DepartmentOption(
                id=8,
                code="ULB",
                name="Urban Local Body",
                is_external=False,
            ),
        ]
        self.assignment: tuple[str, int, float, str] | None = None
        self.district_sync: tuple[str, int | None] | None = None

    def get_report(self, report_id: str) -> ReportForRouting | None:
        return self.report if report_id == self.report.id else None

    def get_govt_report(self, issue_id: str) -> GovtReportForRouting | None:
        return self.govt_report if issue_id == self.govt_report.report_id else None

    def set_missing_district(
        self,
        issue_id: str,
        district_id: int | None,
    ) -> None:
        self.district_sync = (issue_id, district_id)
        if self.govt_report.district_id is None:
            self.govt_report.district_id = district_id

    def get_department_options(self) -> list[DepartmentOption]:
        return self.departments

    def get_district_name(self, district_id: int | None) -> str | None:
        return "Rewari" if district_id == 1 else None

    def assign_department(
        self,
        issue_id: str,
        department_id: int,
        confidence: float,
        model_version: str,
    ) -> bool:
        self.assignment = (issue_id, department_id, confidence, model_version)
        self.govt_report.department_id = department_id
        return True


class FakeModel:
    def __init__(self, decision: RoutingModelOutput) -> None:
        self.decision = decision
        self.called = False

    def classify(self, report, district_name, departments) -> RoutingModelOutput:
        self.called = True
        return self.decision


def test_routes_best_valid_department_even_with_low_confidence() -> None:
    repository = FakeRepository()
    model = FakeModel(
        RoutingModelOutput(
            category="pothole",
            department_code="PWD_BR",
            confidence=0.42,
            reason="The report describes road damage.",
        )
    )
    agent = RoutingAgent(repository, model, "router-v1.0", 0.70)

    result = agent.process("report-1")

    assert result.status == "routed"
    assert result.department_code == "PWD_BR"
    assert result.low_confidence is True
    assert repository.assignment == ("report-1", 3, 0.42, "router-v1.0")
    assert repository.district_sync == ("report-1", 1)


def test_rejects_department_not_in_active_list_without_writing() -> None:
    repository = FakeRepository()
    model = FakeModel(
        RoutingModelOutput(
            category="pothole",
            department_code="MADE_UP",
            confidence=0.9,
            reason="Unknown department.",
        )
    )
    agent = RoutingAgent(repository, model, "router-v1.0", 0.70)

    with pytest.raises(ValueError, match="not active"):
        agent.process("report-1")

    assert repository.assignment is None


def test_existing_department_is_not_overwritten() -> None:
    repository = FakeRepository(department_id=8)
    model = FakeModel(
        RoutingModelOutput(
            category="pothole",
            department_code="PWD_BR",
            confidence=0.9,
            reason="Road damage.",
        )
    )
    agent = RoutingAgent(repository, model, "router-v1.0", 0.70)

    result = agent.process("report-1")

    assert result.status == "skipped_already_assigned"
    assert model.called is False
    assert repository.assignment is None


def test_already_linked_report_is_not_routed_again() -> None:
    repository = FakeRepository(issue_id="canonical-issue")
    model = FakeModel(
        RoutingModelOutput(
            category="pothole",
            department_code="PWD_BR",
            confidence=0.9,
            reason="Road damage.",
        )
    )
    agent = RoutingAgent(repository, model, "router-v1.0", 0.70)

    result = agent.process("report-1")

    assert result.status == "skipped_linked_report"
    assert model.called is False
