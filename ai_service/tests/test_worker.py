import pytest

from app.worker import process_next_job
from app.schemas import PipelineResponse


_JOB = {
    "report_id": "00000000-0000-0000-0000-000000000001",
    "attempts": 1,
    "lease_token": "lease-token-1",
}


class FakeRepository:
    def __init__(self) -> None:
        self.job = _JOB.copy()
        self.completed: tuple[str, str] | None = None
        self.failed: tuple[str, str, str] | None = None

    def claim_next_ai_report_job(self):
        job, self.job = self.job, None
        return job

    def complete_ai_report_job(self, report_id, lease_token) -> bool:
        self.completed = (report_id, lease_token)
        return True

    def fail_ai_report_job(self, report_id, lease_token, error_type) -> str:
        self.failed = (report_id, lease_token, error_type)
        return "pending"


class FakePipeline:
    def __init__(self, status: str) -> None:
        self.status = status

    def process(self, report_id: str) -> PipelineResponse:
        return PipelineResponse(
            report_id=report_id,
            status=self.status,
            agents={},
        )


def test_worker_completes_claimed_job() -> None:
    repository = FakeRepository()

    assert process_next_job(repository, FakePipeline("completed")) is True
    assert repository.completed == (_JOB["report_id"], "lease-token-1")
    assert repository.failed is None


def test_worker_records_partial_failure_for_retry() -> None:
    repository = FakeRepository()

    assert process_next_job(repository, FakePipeline("partial_failure")) is True
    assert repository.failed == (
        _JOB["report_id"],
        "lease-token-1",
        "RuntimeError",
    )
    assert repository.completed is None


def test_worker_does_nothing_when_queue_is_empty() -> None:
    repository = FakeRepository()
    repository.job = None

    assert process_next_job(repository, FakePipeline("completed")) is False
    assert repository.completed is None
