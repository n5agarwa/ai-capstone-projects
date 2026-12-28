from uuid import uuid4

import pytest
from httpx import AsyncClient

pytestmark = pytest.mark.anyio


def submission(number: int = 1) -> dict:
    return {
        "request_id": str(uuid4()),
        "idempotency_key": f"demo-{number}",
        "customer_id": "demo-123",
        "operation_type": "transaction_lookup",
        "payload": {"record_number": number},
    }


async def test_mock_success_rate_limit_and_replay(client: AsyncClient) -> None:
    assert (
        await client.put(
            "/mock/external-api/config",
            json={
                "capacity": 1,
                "window_seconds": 5,
                "latency_ms": 0,
            },
        )
    ).status_code == 200
    body = submission()
    accepted = await client.post("/mock/external-api/submit", json=body)
    assert accepted.status_code == 200
    assert accepted.headers["x-ratelimit-remaining"] == "0"
    repeated = await client.post("/mock/external-api/submit", json=body)
    assert repeated.json() == accepted.json()
    assert repeated.headers["idempotency-replayed"] == "true"
    throttled = await client.post("/mock/external-api/submit", json=submission(2))
    assert throttled.status_code == 429
    assert 1 <= int(throttled.headers["retry-after"]) <= 5
    assert throttled.json()["error"]["code"] == "rate_limited"


@pytest.mark.parametrize(
    ("fault", "status"), [("server_error", 500), ("unavailable", 503), ("permanent", 403)]
)
async def test_mock_deterministic_failures(client: AsyncClient, fault: str, status: int) -> None:
    await client.put(
        "/mock/external-api/config",
        json={
            "fault": fault,
            "fault_every": 1,
            "permanent_status": 403,
            "latency_ms": 0,
        },
    )
    result = await client.post("/mock/external-api/submit", json=submission())
    assert result.status_code == status
    assert result.json()["error"]["code"] == ("permanent_error" if status == 403 else fault)
