"""Exercise the credit guard with a fake transport; these tests make no API calls."""

import json
from pathlib import Path
import runpy

import httpx2
import pytest


SCRIPT = runpy.run_path(str(Path(__file__).parents[1] / "scripts" / "validate_live_api.py"))
BudgetedRealTransport = SCRIPT["BudgetedRealTransport"]
MODEL = SCRIPT["MODEL"]


class FakeTransport(httpx2.AsyncBaseTransport):
    def __init__(self, *, usage=True, timeout=False):
        self.calls = 0
        self.usage = usage
        self.timeout = timeout

    async def handle_async_request(self, request):
        self.calls += 1
        if self.timeout:
            raise TimeoutError("synthetic timeout; no network")
        body = {"model": MODEL}
        if self.usage:
            body["usage"] = {"input_tokens": 1000}
        return httpx2.Response(200, json=body, request=request)


def request(*, model=MODEL, endpoint="https://api.typesafe.ai/v1/systemone"):
    return httpx2.Request("POST", endpoint, json={"model": model, "state": {}, "questions": {}})


async def test_ninth_request_is_blocked_before_network(monkeypatch, tmp_path):
    fake = FakeTransport()
    monkeypatch.setattr(httpx2, "AsyncHTTPTransport", lambda: fake)
    transport = BudgetedRealTransport(tmp_path / "budget.jsonl")
    for _ in range(8):
        await transport.handle_async_request(request())
    with pytest.raises(ValueError, match="budget exhausted"):
        await transport.handle_async_request(request())
    assert fake.calls == 8
    assert transport.reserved_usd < .05
    await transport.aclose()


@pytest.mark.parametrize("request_cap,spending_cap,allowed", [(2, .01, 2), (8, .0042, 1)])
async def test_tighter_demo_limits_are_enforced_before_network(monkeypatch, tmp_path, request_cap, spending_cap, allowed):
    fake = FakeTransport()
    monkeypatch.setattr(httpx2, "AsyncHTTPTransport", lambda: fake)
    transport = BudgetedRealTransport(tmp_path / "budget.jsonl", max_requests=request_cap, max_usd=spending_cap)
    for _ in range(allowed):
        await transport.handle_async_request(request())
    with pytest.raises(ValueError, match="budget exhausted"):
        await transport.handle_async_request(request())
    assert fake.calls == allowed
    await transport.aclose()


async def test_reporting_resume_preserves_the_original_request_cap(monkeypatch, tmp_path):
    fake = FakeTransport()
    monkeypatch.setattr(httpx2, "AsyncHTTPTransport", lambda: fake)
    ledger = tmp_path / "budget.jsonl"
    first = BudgetedRealTransport(ledger)
    for _ in range(7):
        await first.handle_async_request(request())
    await first.aclose()
    resumed = BudgetedRealTransport(ledger, resume=True)
    assert resumed.tokens == 7000
    await resumed.handle_async_request(request())
    with pytest.raises(ValueError, match="budget exhausted"):
        await resumed.handle_async_request(request())
    assert fake.calls == 8 and resumed.tokens == 8000
    await resumed.aclose()


async def test_timeout_stops_egress_and_cannot_be_resumed(monkeypatch, tmp_path):
    fake = FakeTransport(timeout=True)
    monkeypatch.setattr(httpx2, "AsyncHTTPTransport", lambda: fake)
    ledger = tmp_path / "budget.jsonl"
    transport = BudgetedRealTransport(ledger)
    with pytest.raises(TimeoutError):
        await transport.handle_async_request(request())
    with pytest.raises(ValueError, match="budget exhausted"):
        await transport.handle_async_request(request())
    with pytest.raises(ValueError, match="incomplete, failed or invalid"):
        BudgetedRealTransport(ledger, resume=True)
    assert fake.calls == 1
    assert json.loads(ledger.read_text())["event"] == "attempt_reserved"
    await transport.aclose()


async def test_missing_usage_stops_egress(monkeypatch, tmp_path):
    fake = FakeTransport(usage=False)
    monkeypatch.setattr(httpx2, "AsyncHTTPTransport", lambda: fake)
    transport = BudgetedRealTransport(tmp_path / "budget.jsonl")
    await transport.handle_async_request(request())
    with pytest.raises(ValueError, match="budget exhausted"):
        await transport.handle_async_request(request())
    assert fake.calls == 1 and transport.reported_usage_requests == 0
    await transport.aclose()


@pytest.mark.parametrize("changes", [
    {"model": "jev-latest"},
    {"endpoint": "https://example.invalid/v1/systemone"},
    {"endpoint": "https://api.typesafe.ai/v1/other"},
])
async def test_unverified_model_or_endpoint_is_blocked_before_network(monkeypatch, tmp_path, changes):
    fake = FakeTransport()
    monkeypatch.setattr(httpx2, "AsyncHTTPTransport", lambda: fake)
    transport = BudgetedRealTransport(tmp_path / "budget.jsonl")
    with pytest.raises(ValueError):
        await transport.handle_async_request(request(**changes))
    assert fake.calls == 0 and transport.attempts == 0
    await transport.aclose()
