from datetime import datetime, timedelta, timezone

from app.agents import location
from app.agents.duplicate import DuplicateAgent
from app.agents.location import LocationAgent
from app.agents.priority import PriorityAgent
from app.agents.severity import severity_level_for_score
from app.schemas import (
    DepartmentOption,
    DuplicateCandidate,
    DuplicateModelOutput,
    GovtReportForRouting,
    PriorityAssessment,
    ReportForRouting,
)


def _report(
    report_id: str = "report-1",
    latitude: float | None = 27.98,
    longitude: float | None = 76.10,
    created_at: datetime | None = None,
) -> ReportForRouting:
    return ReportForRouting(
        id=report_id,
        **{
            "Issue Type": "Road damage",
            "Description": "Large pothole on road",
            "district_id": 1,
            "latitude": latitude,
            "longitude": longitude,
            "created_at": created_at or datetime.now(timezone.utc),
            "issue_id": report_id,
        },
    )


def test_location_flags_exif_mismatch_and_keeps_submitted_coordinates(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        location,
        "extract_exif_gps",
        lambda _: (28.0, 76.2),
    )
    assessment = LocationAgent(20).assess(_report(), [b"test"])

    assert assessment.mismatch is True
    assert assessment.latitude == 27.98
    assert assessment.longitude == 76.10
    assert assessment.confidence < 0.5


def test_location_uses_exif_when_it_matches_submitted_coordinates(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        location,
        "extract_exif_gps",
        lambda _: (27.98001, 76.10001),
    )
    assessment = LocationAgent(20).assess(_report(), [b"test"])

    assert assessment.mismatch is False
    assert assessment.exif_present is True
    assert assessment.confidence > 0.8


class FakeDuplicateRepository:
    def __init__(self) -> None:
        self.linked: tuple[str, str] | None = None
        self.candidate = DuplicateCandidate(
            report_id="master-1",
            issue_type="Road damage",
            description="Pothole near the bus stop",
            latitude=27.98001,
            longitude=76.10001,
            created_at=datetime.now(timezone.utc) - timedelta(days=5),
        )

    def get_duplicate_candidates(self, **_) -> list[DuplicateCandidate]:
        return [self.candidate]

    def link_duplicate(self, report_id: str, master_issue_id: str) -> bool:
        self.linked = (report_id, master_issue_id)
        return True


class FakeDuplicateModel:
    def __init__(self, decision: DuplicateModelOutput) -> None:
        self.decision = decision

    def compare(self, report, candidates) -> DuplicateModelOutput:
        return self.decision


def test_duplicate_links_only_above_confidence_threshold() -> None:
    repository = FakeDuplicateRepository()
    model = FakeDuplicateModel(
        DuplicateModelOutput(
            same_issue=True,
            candidate_report_id="master-1",
            confidence=0.93,
            reason="Same pothole location and description.",
        )
    )
    agent = DuplicateAgent(repository, model, confidence_threshold=0.90)

    result = agent.process(_report(), 3, 27.98, 76.10)

    assert result is not None
    assert repository.linked == ("report-1", "master-1")


def test_duplicate_does_not_link_when_confidence_is_low() -> None:
    repository = FakeDuplicateRepository()
    model = FakeDuplicateModel(
        DuplicateModelOutput(
            same_issue=True,
            candidate_report_id="master-1",
            confidence=0.65,
            reason="The issues may be related.",
        )
    )
    agent = DuplicateAgent(repository, model, confidence_threshold=0.90)

    agent.process(_report(), 3, 27.98, 76.10)

    assert repository.linked is None


def test_severity_bands_derive_from_score() -> None:
    assert severity_level_for_score(20) == "Low"
    assert severity_level_for_score(21) == "Moderate"
    assert severity_level_for_score(60) == "High"
    assert severity_level_for_score(61) == "Very High"
    assert severity_level_for_score(81) == "Critical"


class FakePriorityRepository:
    def __init__(self, population) -> None:
        self.population = population
        self.saved: tuple[str, PriorityAssessment, str] | None = None
        self.saved_items: list[tuple[str, PriorityAssessment, str]] = []

    def get_priority_population(self, **_) -> list:
        return self.population

    def save_priority(
        self,
        report_id: str,
        assessment: PriorityAssessment,
        model_version: str,
    ) -> bool:
        self.saved = (report_id, assessment, model_version)
        self.saved_items.append((report_id, assessment, model_version))
        return True


def test_priority_rank_reflects_severity_within_district() -> None:
    current_report = _report()
    current_govt = GovtReportForRouting(
        report_id=current_report.id,
        department_id=3,
        district_id=1,
        status="Reported",
        reporter_count=2,
        severity_score=80,
        severity_confidence=0.9,
        department_confidence=0.9,
    )
    lower_report = _report("report-2")
    lower_govt = GovtReportForRouting(
        report_id=lower_report.id,
        department_id=3,
        district_id=1,
        status="Reported",
        reporter_count=1,
        severity_score=20,
    )
    repository = FakePriorityRepository(
        [(current_report, current_govt), (lower_report, lower_govt)]
    )
    agent = PriorityAgent(repository, "priority-v1.0")

    result = agent.process(current_report, current_govt, 0.9)

    assert result is not None
    assert result.district_rank == 1
    assert result.district_count == 2
    assert result.state_score > 0
    assert repository.saved is not None
    assert {saved[0] for saved in repository.saved_items} == {
        "report-1",
        "report-2",
    }


def test_priority_recalculates_reports_that_already_have_scores() -> None:
    current_report = _report()
    current_govt = GovtReportForRouting(
        report_id=current_report.id,
        department_id=3,
        district_id=1,
        status="Reported",
        reporter_count=4,
        severity_score=80,
        severity_confidence=0.9,
        priority_score_state=20,
        priority_score_district=30,
        priority_confidence_state=0.8,
        priority_confidence_district=0.8,
        priority_calculated_at=datetime.now(timezone.utc),
    )
    other_report = _report("report-2")
    other_govt = GovtReportForRouting(
        report_id=other_report.id,
        department_id=3,
        district_id=1,
        status="Reported",
        reporter_count=1,
        severity_score=20,
        priority_score_state=10,
        priority_score_district=20,
        priority_calculated_at=datetime.now(timezone.utc),
    )
    repository = FakePriorityRepository(
        [(current_report, current_govt), (other_report, other_govt)]
    )
    agent = PriorityAgent(repository, "priority-v1.0")

    assessment = agent.process(current_report, current_govt, 0.9)

    assert assessment is not None
    assert assessment.state_score != 20
    assert len(repository.saved_items) == 2
