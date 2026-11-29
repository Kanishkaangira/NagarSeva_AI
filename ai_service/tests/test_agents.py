from datetime import datetime, timedelta, timezone

from app.agents import location
from app.agents.duplicate import DuplicateAgent
from app.agents.location import LocationAgent
from app.agents.priority import PriorityAgent
from app.agents.severity import SeverityAgent, severity_level_for_score
from app.schemas import (
    DepartmentOption,
    DuplicateCandidate,
    DuplicateModelOutput,
    GovtReportForRouting,
    LocationModelOutput,
    PriorityAssessment,
    ReportForRouting,
    SeverityEvidence,
    SeverityModelOutput,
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
    assert assessment.location == "GPS coordinates: 27.980010, 76.100010"


def test_extract_exif_gps_converts_dms_coordinates(monkeypatch) -> None:
    class FakeExif:
        def get_ifd(self, tag):
            assert tag == location._GPS_INFO_TAG
            return {
                1: "N",
                2: (28, 24, 0),
                3: "E",
                4: (77, 19, 3),
            }

    class FakeImage:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

        def getexif(self):
            return FakeExif()

    monkeypatch.setattr(location.Image, "open", lambda _: FakeImage())

    assert location.extract_exif_gps(b"image") == (28.4, 77.3175)


class FakeLocationModel:
    def __init__(self, result: LocationModelOutput) -> None:
        self.result = result

    def extract(self, report, image_data) -> LocationModelOutput:
        return self.result


def test_location_extracts_explicit_image_text_coordinates(monkeypatch) -> None:
    monkeypatch.setattr(location, "extract_exif_gps", lambda _: None)
    model = FakeLocationModel(
        LocationModelOutput(
            location_text="Sector 15, Faridabad",
            latitude="28.4089",
            longitude="77.3175",
            confidence=0.95,
        )
    )

    assessment = LocationAgent(20, model).assess(
        _report(latitude=None, longitude=None),
        [b"test"],
    )

    assert assessment.latitude == 28.4089
    assert assessment.longitude == 77.3175
    assert assessment.location == "Sector 15, Faridabad"
    assert assessment.confidence == 0.65
    assert assessment.flags == ["image_text_coordinates_unverified"]


def test_location_keeps_submitted_coordinates_when_image_text_disagrees(
    monkeypatch,
) -> None:
    monkeypatch.setattr(location, "extract_exif_gps", lambda _: None)
    model = FakeLocationModel(
        LocationModelOutput(
            location_text="Sector 15, Faridabad",
            latitude="28.4089",
            longitude="77.3175",
            confidence=0.95,
        )
    )

    assessment = LocationAgent(20, model).assess(_report(), [b"test"])

    assert assessment.mismatch is True
    assert assessment.latitude == 27.98
    assert assessment.longitude == 76.10
    assert assessment.flags == ["image_text_mismatch"]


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


class FakeSeverityRepository:
    def __init__(self) -> None:
        self.saved: tuple[str, int, str, float, str, bool, str] | None = None

    def save_severity(
        self,
        report_id: str,
        severity_score: int,
        severity_level: str,
        confidence: float,
        reason: str,
        mismatch: bool,
        image_quality: str,
    ) -> bool:
        self.saved = (
            report_id,
            severity_score,
            severity_level,
            confidence,
            reason,
            mismatch,
            image_quality,
        )
        return True


class FakeSeverityModel:
    def __init__(self) -> None:
        self.inputs: tuple[ReportForRouting, str | None, list[bytes]] | None = None

    def assess(self, report, category, image_data) -> SeverityModelOutput:
        self.inputs = (report, category, image_data)
        return SeverityModelOutput(
            severity_score=92,
            confidence=0.91,
            reason="The image shows extensive road damage.",
            mismatch=False,
            image_quality="ok",
        )


def test_severity_replaces_default_score_and_uses_report_image() -> None:
    repository = FakeSeverityRepository()
    model = FakeSeverityModel()
    report = _report()
    image_data = [b"report-image"]
    agent = SeverityAgent(repository, model)

    result = agent.process(
        report=report,
        existing_confidence=None,
        category="Road damage",
        image_data=image_data,
    )

    assert result is not None
    assert result.score_saved is True
    assert result.assessment.reason == "The image shows extensive road damage."
    assert model.inputs == (report, "Road damage", image_data)
    assert repository.saved == (
        "report-1",
        92,
        "Critical",
        0.91,
        "The image shows extensive road damage.",
        False,
        "ok",
    )


def test_severity_skips_only_when_ai_confidence_already_exists() -> None:
    repository = FakeSeverityRepository()
    model = FakeSeverityModel()
    agent = SeverityAgent(repository, model)

    result = agent.process(
        report=_report(),
        existing_confidence=0.8,
        category="Road damage",
        image_data=[b"report-image"],
        existing_evidence=SeverityEvidence(
            reason="The photo shows a deep pothole.",
            mismatch=False,
            image_quality="ok",
        ),
    )

    assert result is None
    assert model.inputs is None
    assert repository.saved is None


def test_severity_refreshes_missing_evidence_without_changing_existing_score() -> None:
    repository = FakeSeverityRepository()
    model = FakeSeverityModel()
    agent = SeverityAgent(repository, model)
    report = _report()

    result = agent.process(
        report=report,
        existing_confidence=0.8,
        category="Road damage",
        image_data=[b"report-image"],
    )

    assert result is not None
    assert result.score_saved is False
    assert model.inputs == (report, "Road damage", [b"report-image"])
    assert result.assessment.reason == "The image shows extensive road damage."
    assert repository.saved is None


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


def test_priority_explanations_use_plain_language_and_show_factor_reasons() -> None:
    report = _report(created_at=datetime.now(timezone.utc) - timedelta(days=12))
    govt_report = GovtReportForRouting(
        report_id=report.id,
        department_id=3,
        district_id=1,
        status="Reopened",
        reporter_count=3,
        severity_score=80,
        severity_level="Very High",
    )
    repository = FakePriorityRepository([(report, govt_report)])
    agent = PriorityAgent(repository, "priority-v1.0")

    assessment = agent.process(report, govt_report, 0.9)

    assert assessment is not None
    assert "assessed as Very High" in assessment.state_explanation
    assert "open for 12 days" in assessment.state_explanation
    assert "Several residents" in assessment.state_explanation
    assert "reopened, indicating that further follow-up" in assessment.state_explanation
    assert "make this a case for prompt review" in assessment.state_explanation
    assert "No photo-based description of the damage is saved" in assessment.state_explanation
    assert "80/100" not in assessment.state_explanation
    assert "severity alone does not determine" not in assessment.state_explanation
    assert "priority rules" not in assessment.state_explanation
    assert "#1" not in assessment.district_explanation
    factors = {factor.factor: factor for factor in assessment.state_factors}
    assert "Severity was assessed at 80/100" in factors["severity"].explanation
    assert "12 days" in factors["age"].explanation
    assert "3 distinct reporters" in factors["reporters"].explanation
    assert "has been reopened" in factors["reopened"].explanation


def test_priority_explanation_uses_severity_evidence_and_recorded_location() -> None:
    report = _report()
    govt_report = GovtReportForRouting(
        report_id=report.id,
        department_id=3,
        district_id=1,
        location="Sector 15, Faridabad",
        severity_score=82,
        severity_level="Critical",
        reporter_count=2,
    )
    evidence = SeverityEvidence(
        reason="The photo shows a deep pothole that may force vehicles to swerve.",
        mismatch=False,
        image_quality="ok",
    )
    repository = FakePriorityRepository([(report, govt_report)])
    agent = PriorityAgent(repository, "priority-v1.0")

    assessment = agent.process(report, govt_report, 0.9, evidence)

    assert assessment is not None
    assert "deep pothole" in assessment.state_explanation
    assert "Sector 15, Faridabad" in assessment.state_explanation
    assert "state priority score of" not in assessment.state_explanation
    assert "points" not in assessment.state_explanation
    assert assessment.severity_evidence == evidence
    assert "deep pothole" in assessment.district_explanation


def test_priority_recalculates_reports_that_already_have_scores() -> None:
    current_report = _report()
    existing_evidence = SeverityEvidence(
        reason="The photo shows a deep pothole.",
        mismatch=False,
        image_quality="ok",
    )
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
        priority_breakdown={
            "severity_evidence": existing_evidence.model_dump(mode="json")
        },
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
    assert assessment.severity_evidence == existing_evidence
    assert len(repository.saved_items) == 2
