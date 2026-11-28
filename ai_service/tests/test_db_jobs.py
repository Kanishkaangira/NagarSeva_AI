from types import SimpleNamespace

from app.db import SupabaseRepository


class FakeRPC:
    def __init__(self, response) -> None:
        self.response = response

    def execute(self):
        return self.response


class FakeClient:
    def __init__(self, response) -> None:
        self.response = response
        self.call: tuple[str, dict] | None = None

    def rpc(self, function_name: str, params: dict):
        self.call = (function_name, params)
        return FakeRPC(self.response)


def test_claim_rpc_returns_one_job_with_lease() -> None:
    job = {
        "report_id": "00000000-0000-0000-0000-000000000001",
        "attempts": 1,
        "lease_token": "lease-token",
    }
    client = FakeClient(SimpleNamespace(data=[job]))

    claimed = SupabaseRepository(client).claim_next_ai_report_job()

    assert claimed == job
    assert client.call == ("claim_ai_report_job", {})


def test_claim_rpc_returns_none_when_queue_is_empty() -> None:
    client = FakeClient(SimpleNamespace(data=[]))

    assert SupabaseRepository(client).claim_next_ai_report_job() is None


def test_failure_rpc_sends_only_report_id_lease_and_error_type() -> None:
    client = FakeClient(SimpleNamespace(data="pending"))
    repository = SupabaseRepository(client)

    result = repository.fail_ai_report_job(
        "00000000-0000-0000-0000-000000000001",
        "lease-token",
        "RuntimeError",
    )

    assert result == "pending"
    assert client.call == (
        "fail_ai_report_job",
        {
            "p_report_id": "00000000-0000-0000-0000-000000000001",
            "p_lease_token": "lease-token",
            "p_error": "RuntimeError",
        },
    )
