from types import SimpleNamespace

from app.agents.severity import SeverityAgentResult
from app.pipeline import ReportPipeline
from app.schemas import (
    GovtReportForRouting,
    LocationAssessment,
    ReportForRouting,
    RoutingResponse,
    SeverityModelOutput,
)


class FakeRepository:
    def __init__(self) -> None:
        self.report = ReportForRouting(
            id="report-1",
            **{
                "Issue Type": "Road damage",
                "Description": "Large pothole on the road",
                "district_id": 1,
                "issue_id": None,
                "image_urls": ["report-image"],
            },
        )
        self.govt_report = GovtReportForRouting(
            report_id="report-1",
            district_id=1,
            severity_score=50,
        )
        self.location_text_updates: list[tuple[str, str]] = []
        self.coordinate_updates: list[tuple[str, float | None, float | None]] = []
        self.issue_id_updates: list[str] = []

    def get_report(self, report_id: str) -> ReportForRouting | None:
        return self.report if report_id == self.report.id else None

    def get_govt_report(self, issue_id: str) -> GovtReportForRouting | None:
        return self.govt_report if issue_id == self.govt_report.report_id else None

    def set_missing_issue_id(self, report_id: str) -> bool:
        self.issue_id_updates.append(report_id)
        self.report.issue_id = report_id
        return True

    def download_report_images(
        self,
        report_id: str,
        image_urls: list[str],
        limit: int,
    ) -> list[bytes]:
        return [b"report-image"]

    def update_missing_location(
        self,
        report_id: str,
        latitude: float | None,
        longitude: float | None,
    ) -> bool:
        self.coordinate_updates.append((report_id, latitude, longitude))
        return True

    def update_missing_location_text(
        self,
        report_id: str,
        location: str,
    ) -> bool:
        self.location_text_updates.append((report_id, location))
        return True


class FakeRoutingAgent:
    def __init__(self, repository, events, fail: bool = False) -> None:
        self.repository = repository
        self.events = events
        self.fail = fail

    def process(self, report_id: str) -> RoutingResponse:
        self.events.append("routing")
        if self.fail:
            raise RuntimeError("routing unavailable")
        self.repository.govt_report.department_id = 7
        return RoutingResponse(
            status="routed",
            report_id=report_id,
            department_code="PWD",
            department_name="Public Works Department",
            confidence=0.9,
        )


class FakeLocationAgent:
    def __init__(self, events) -> None:
        self.events = events
        self.image_data: list[bytes] | None = None

    def assess(self, report, image_data) -> LocationAssessment:
        self.events.append("location")
        self.image_data = image_data
        return LocationAssessment(
            latitude=28.4089,
            longitude=77.3175,
            location="Sector 15, Faridabad",
            confidence=0.9,
        )


class FakeDuplicateAgent:
    def __init__(self, events) -> None:
        self.events = events
        self.calls: list[dict] = []

    def process(self, **kwargs):
        self.events.append("duplicate")
        self.calls.append(kwargs)
        return None


class FakeSeverityAgent:
    def __init__(self, repository, events) -> None:
        self.repository = repository
        self.events = events
        self.calls: list[dict] = []

    def process(self, **kwargs) -> SeverityModelOutput:
        self.events.append("severity")
        self.calls.append(kwargs)
        self.repository.govt_report.severity_score = 92
        self.repository.govt_report.severity_confidence = 0.91
        return SeverityAgentResult(
            assessment=SeverityModelOutput(
                severity_score=92,
                confidence=0.91,
                reason="Extensive damage is visible in the report image.",
                mismatch=False,
                image_quality="ok",
            ),
            score_saved=True,
        )


class FakePriorityAgent:
    def __init__(self, events) -> None:
        self.events = events

    def process(self, **kwargs):
        if kwargs["govt_report"].department_id is None:
            return None
        self.events.append("priority")
        return None


def _pipeline(repository, routing_agent, events) -> ReportPipeline:
    return ReportPipeline(
        repository=repository,
        settings=SimpleNamespace(
            duplicate_threshold=0.9,
            govt_report_wait_attempts=1,
            govt_report_wait_seconds=0.01,
            max_images=3,
        ),
        location_agent=FakeLocationAgent(events),
        routing_agent=routing_agent,
        duplicate_agent=FakeDuplicateAgent(events),
        severity_agent=FakeSeverityAgent(repository, events),
        priority_agent=FakePriorityAgent(events),
    )


def test_pipeline_routes_first_and_saves_image_location_before_later_agents() -> None:
    repository = FakeRepository()
    events: list[str] = []
    routing_agent = FakeRoutingAgent(repository, events)
    pipeline = _pipeline(repository, routing_agent, events)

    result = pipeline.process("report-1")

    assert events == ["routing", "location", "duplicate", "severity", "priority"]
    assert repository.location_text_updates == [
        ("report-1", "Sector 15, Faridabad")
    ]
    assert repository.issue_id_updates == ["report-1"]
    assert repository.coordinate_updates == [
        ("report-1", 28.4089, 77.3175)
    ]
    assert result.agents["severity"]["severity_score"] == 92


def test_pipeline_skips_duplicate_detection_when_routing_failed() -> None:
    repository = FakeRepository()
    events: list[str] = []
    routing_agent = FakeRoutingAgent(repository, events, fail=True)
    pipeline = _pipeline(repository, routing_agent, events)

    result = pipeline.process("report-1")

    assert events == ["routing", "location", "severity"]
    assert result.status == "partial_failure"
    assert result.agents["duplicate"]["status"] == "skipped_missing_department"
