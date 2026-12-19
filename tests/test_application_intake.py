from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from jevloan.api.app import create_app
from jevloan.config import RuntimeConfig
from jevloan.jev.chaos import CountingTransport, StatusTransport
from jevloan.jev.sim_rules import REGISTRY
from jevloan.jev.simulator import SimulatedJevTransport


@pytest.fixture
def loan_input():
    return dict(
        segment="salaried_personal", loan_amount_inr=500000, tenure_months=36, annual_rate_pct=12,
        employment_type="salaried", age_years=35, years_in_job_or_business=5,
        declared_monthly_income_inr=75000, verified_monthly_income_inr=75000, existing_emi_inr=5000,
        bureau_score=750, active_loans=1, max_dpd_12m=0, enquiries_6m=1,
        writeoffs_or_settlements=0, bureau_history_months=48, income_volatility_cv=.1,
        income_history_months=24, income_proof_age_months=0, address_proof_age_months=0,
        bank_months_covered=6, bank_most_recent_month_age=0, avg_monthly_credits_inr=75000,
        emi_bounces_6m=0, pan_aadhaar_linked=True, phone_vintage_months=48,
        email_domain_type="free", address_shared_with_other_apps=0, bureau_history_vs_age_consistent=True,
    )


def workspace(tmp_path, *, backend="sim", transport=None):
    runtime = RuntimeConfig(backend=backend, book_path=str(tmp_path / "missing-book.jsonl"),
                            db_path=str(tmp_path / "workspace.db"), timeout_budget_s=2)
    transport = transport or CountingTransport(SimulatedJevTransport(rules=REGISTRY, latency_ms=(0, 0)))
    return create_app(runtime, transport=transport), runtime, transport


def create(client, loan_input, key=None):
    return client.post("/api/v1/applications", json=loan_input, headers={"Idempotency-Key": key or str(uuid4())})


def test_creation_is_free_and_idempotent_and_survives_restart(tmp_path, loan_input):
    app, runtime, transport = workspace(tmp_path)
    key = str(uuid4())
    with TestClient(app) as client:
        created = create(client, loan_input, key)
        assert created.status_code == 201
        body = created.json()
        assert created.headers["location"] == body["url"]
        repeated = create(client, loan_input, key)
        assert repeated.status_code == 200
        assert repeated.json()["file_id"] == body["file_id"]
        assert create(client, {**loan_input, "loan_amount_inr": 600000}, key).status_code == 409
        assert not transport.requests
        assert client.get("/api/v1/metrics").json()["files"] == 1
        assert body["file_id"] in client.get("/applications").text
        page = client.get(body["url"]).text
        assert "16,607" in page
        assert "Request appraisal" in page
        assert "ABCDE1234F" not in page
        assert client.get("/api/v1/health").json()["audit_ok"]
    with TestClient(create_app(runtime)) as client:
        assert client.get(body["url"]).status_code == 200
        assert client.get("/api/v1/metrics").json()["files"] == 1


def test_model_receives_created_loan_and_repeat_requests_use_saved_output(tmp_path, loan_input, monkeypatch):
    # Real-backend routing is tested with a wholly local transport; no vendor connection is possible.
    monkeypatch.setenv("TYPESAFE_API_KEY", "local-test-key")
    app, runtime, transport = workspace(tmp_path, backend="real")
    with TestClient(app) as client:
        created = create(client, loan_input).json()
        file_id = created["file_id"]
        score_url = f"/api/v1/files/{file_id}/score"
        assert "one paid Jev API request" in client.get(created["url"]).text
        scored = client.post(score_url)
        assert scored.status_code == 200
        result = scored.json()
        assert result["answers"] and result["probabilities"]
        assert result["model"]["backend"] == "real"
        assert result["model"]["failure"] is None
        assert result["advisory_only"]
        assert len(transport.requests) == 1
        state = transport.requests[0]["state"]
        assert state["application"]["loan_amount_band"] == "5-10L"
        assert state["income"]["verified_monthly_income_band"] == "75k-1L"
        assert state["obligations"]["foir_pct_band"] == "<30"
        assert "Sample Borrower" not in str(state)
        assert "labels" not in state
        for params in ({}, {"retry": "true"}):
            assert client.post(score_url, params=params).json()["cached"] is True
        page = client.get(created["url"])
        assert page.status_code == 200
        assert "Advisory appraisal" in page.text
        assert "C_capacity" in page.text
        assert len(transport.requests) == 1
        assert client.post(score_url, params={"stage": "monitoring"}).status_code == 409
        assert client.post(score_url, params={"stage": "sanction_docs"}).status_code == 409
    with TestClient(create_app(runtime)) as client:
        assert client.post(score_url).json()["cached"] is True
        assert client.get(created["url"]).status_code == 200


@pytest.mark.parametrize("change", [
    {"loan_amount_inr": -1}, {"tenure_months": 0}, {"verified_monthly_income_inr": 0},
    {"bureau_score": 1000}, {"income_volatility_cv": "nan"}, {"age_years": 16},
    {"annual_rate_pct": 1e-40},
    {"years_in_job_or_business": 60}, {"segment": "secured_home"}, {"segment": "msme_business", "employment_type": "business_owner"},
    {"applicant_name": "Do not collect raw identifiers"},
])
def test_invalid_intake_does_not_create_or_call_model(tmp_path, loan_input, change):
    app, _, transport = workspace(tmp_path)
    with TestClient(app) as client:
        assert create(client, {**loan_input, **change}).status_code == 422
        assert client.get("/api/v1/metrics").json()["files"] == 0
        assert not transport.requests


@pytest.mark.parametrize("segment,employment,extras", [
    ("self_employed", "self_employed", {}),
    ("msme_business", "business_owner", {"gst": {"turnover_12m_inr": 900000, "bank_credits_12m_inr": 900000, "filings_on_time_12m": 12, "months_filed": 12}}),
    ("secured_home", "salaried", {"property": {"market_value_inr": 1000000, "valuation_2_inr": 900000, "title_status": "clear", "legal_opinion": "positive"}}),
    ("secured_home", "self_employed", {"property": {"market_value_inr": 1000000, "valuation_2_inr": 900000, "title_status": "disputed", "legal_opinion": "adverse"}}),
])
def test_all_loan_segments_reach_model_without_pii(tmp_path, loan_input, segment, employment, extras):
    app, _, transport = workspace(tmp_path)
    with TestClient(app) as client:
        response = create(client, {**loan_input, "segment": segment, "employment_type": employment, **extras})
        assert response.status_code == 201
        scored = client.post(f"/api/v1/files/{response.json()['file_id']}/score")
        assert scored.status_code == 200
        assert scored.json()["model"]["failure"] is None
        assert len(transport.requests) == 1
        assert client.get(response.json()["url"]).status_code == 200


def test_simultaneous_appraisal_requests_make_at_most_one_model_call(tmp_path, loan_input):
    transport = CountingTransport(SimulatedJevTransport(rules=REGISTRY, latency_ms=(100, 100)))
    app, _, _ = workspace(tmp_path, transport=transport)
    with TestClient(app) as client:
        file_id = create(client, loan_input).json()["file_id"]
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(lambda _: client.post(f"/api/v1/files/{file_id}/score"), range(2)))
        assert any(response.status_code == 200 for response in responses)
        assert all(response.status_code in (200, 409) for response in responses)
        assert len(transport.requests) == 1
        assert client.post(f"/api/v1/files/{file_id}/score").json()["cached"] is True


def test_failed_appraisal_requires_explicit_retry(tmp_path, loan_input):
    app, _, transport = workspace(tmp_path, transport=CountingTransport(StatusTransport(500)))
    with TestClient(app) as client:
        created = create(client, loan_input).json()
        url = f"/api/v1/files/{created['file_id']}/score"
        first = client.post(url).json()
        assert first["outcome"] == "HUMAN_REVIEW"
        assert first["model"]["failure"] == "api_error"
        assert first["probabilities"] == []
        assert client.post(url).json()["cached"] is True
        assert len(transport.requests) == 1
        assert "Retry appraisal" in client.get(created["url"]).text
        assert client.post(url, params={"retry": "true"}).status_code == 200
        assert len(transport.requests) == 2
