from types import SimpleNamespace

from app.db import SupabaseRepository
from app.schemas import PriorityAssessment, PriorityFactor, SeverityEvidence


class FakeQuery:
    def __init__(self) -> None:
        self.payload: dict | None = None
        self.filters: list[tuple[str, str, object]] = []

    def update(self, payload: dict):
        self.payload = payload
        return self

    def eq(self, column: str, value: object):
        self.filters.append(("eq", column, value))
        return self

    def is_(self, column: str, value: object):
        self.filters.append(("is", column, value))
        return self

    def select(self, column: str):
        return self

    def execute(self):
        return SimpleNamespace(data=[{"report_id": "report-1"}])


class FakeClient:
    def __init__(self) -> None:
        self.query = FakeQuery()
        self.table_name: str | None = None

    def table(self, table_name: str) -> FakeQuery:
        self.table_name = table_name
        return self.query


def test_save_severity_replaces_default_level_when_ai_confidence_is_missing() -> None:
    client = FakeClient()
    repository = SupabaseRepository(client)

    saved = repository.save_severity(
        report_id="report-1",
        severity_score=92,
        severity_level="Critical",
        confidence=0.91,
        reason="The photo shows a deep pothole.",
        mismatch=False,
        image_quality="ok",
    )

    assert saved is True
    assert client.query.payload == {
        "severity_score": 92,
        "severity_level": "Critical",
        "severity_confidence": 0.91,
        "priority_breakdown": {
            "severity_evidence": {
                "reason": "The photo shows a deep pothole.",
                "mismatch": False,
                "image_quality": "ok",
            }
        },
    }
    assert ("eq", "report_id", "report-1") in client.query.filters
    assert ("is", "severity_confidence", "null") in client.query.filters


def test_set_missing_issue_id_makes_new_report_eligible_for_duplicate_linking() -> None:
    client = FakeClient()
    repository = SupabaseRepository(client)

    updated = repository.set_missing_issue_id("report-1")

    assert updated is True
    assert client.table_name == "UserReport"
    assert client.query.payload == {"issue_id": "report-1"}
    assert ("eq", "id", "report-1") in client.query.filters
    assert ("is", "issue_id", "null") in client.query.filters


def test_save_priority_persists_plain_language_explanations() -> None:
    client = FakeClient()
    repository = SupabaseRepository(client)
    assessment = PriorityAssessment(
        state_score=64,
        district_score=80,
        state_confidence=0.9,
        district_confidence=0.8,
        state_explanation="Severity and report age produce a state priority of 64/100.",
        district_explanation="This report ranks #2 of 5 reports in its district.",
        state_factors=[
            PriorityFactor(
                factor="severity",
                raw_value=80,
                weight=0.55,
                points=44,
                explanation="Severity is 80/100 and adds 44 points.",
            )
        ],
        district_rank=2,
        district_count=5,
        severity_evidence=SeverityEvidence(
            reason="The photo shows extensive road damage.",
            mismatch=False,
            image_quality="ok",
        ),
    )

    saved = repository.save_priority("report-1", assessment, "priority-v1.0")

    assert saved is True
    assert client.query.payload["priority_breakdown"]["state"]["explanation"] == (
        assessment.state_explanation
    )
    assert client.query.payload["priority_breakdown"]["district"]["explanation"] == (
        assessment.district_explanation
    )
    assert client.query.payload["priority_breakdown"]["severity_evidence"] == (
        assessment.severity_evidence.model_dump(mode="json")
    )
