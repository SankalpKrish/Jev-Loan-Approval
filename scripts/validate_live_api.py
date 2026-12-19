"""Eight-request, isolated real-API smoke check. Default is a free dry run.

Run with .venv/bin/python scripts/validate_live_api.py --execute.
No retries, no full-book replay, and no changes to the running preview backend.
"""

import argparse
from dataclasses import asdict
from datetime import UTC, datetime
import json
import re
from uuid import uuid4

from fastapi.testclient import TestClient
import httpx2

from jevloan.api.app import create_app
from jevloan.api.application_input import ApplicationInput, build_application
from jevloan.api.application_store import ApplicationStore
from jevloan.config import load_runtime, resolve_path
from jevloan.data.schema import LoanFile, load_book, write_book
from jevloan.eval.baseline import rule_answers
from jevloan.pipeline.runner import _prepare_stage
from jevloan.pii.gate import PIIGate

MAX_REQUESTS = 8
MAX_USD = .05
USD_PER_MILLION = .042  # verified https://docs.typesafe.ai/models on 2026-10-01
RESERVED_TOKENS_PER_REQUEST = 100_000  # exceeds the documented 64k context, including overhead
MODEL = "jev-1.13.0"  # pin the verified model/price; do not follow an alias during validation


def scenarios():
    healthy = dict(
        segment="salaried_personal", loan_amount_inr=500000, tenure_months=36, annual_rate_pct=12,
        employment_type="salaried", age_years=35, years_in_job_or_business=5,
        declared_monthly_income_inr=75000, verified_monthly_income_inr=75000, existing_emi_inr=5000,
        bureau_score=750, active_loans=1, max_dpd_12m=0, enquiries_6m=1,
        writeoffs_or_settlements=0, bureau_history_months=48, income_volatility_cv=.1,
        income_history_months=24, income_proof_age_months=0, address_proof_age_months=0,
        bank_months_covered=12, bank_most_recent_month_age=0, avg_monthly_credits_inr=75000,
        emi_bounces_6m=0, pan_aadhaar_linked=True, phone_vintage_months=48,
        email_domain_type="free", address_shared_with_other_apps=0, bureau_history_vs_age_consistent=True,
    )
    proceed = "PROCEED_TO_SANCTIONING_AUTHORITY"
    return [
        ("eligible_salaried", healthy, proceed),
        ("self_employed_incoherent_income", {**healthy, "segment": "self_employed", "employment_type": "self_employed",
                                             "declared_monthly_income_inr": 400000}, "DEFICIENCY_NOTICE"),
        ("eligible_msme", {**healthy, "segment": "msme_business", "employment_type": "business_owner",
                           "gst": {"turnover_12m_inr": 900000, "bank_credits_12m_inr": 900000,
                                   "filings_on_time_12m": 12, "months_filed": 12}}, proceed),
        ("eligible_home", {**healthy, "segment": "secured_home",
                           "property": {"market_value_inr": 1000000, "valuation_2_inr": 950000,
                                        "title_status": "clear", "legal_opinion": "positive"}}, proceed),
        ("high_volatility_capacity_deduction", {**healthy, "income_volatility_cv": .4}, proceed),
        ("low_bureau_cannot_be_compensated", {**healthy, "bureau_score": 625}, "DECLINE_RECOMMENDED"),
    ]


def documents(source_book):
    # Regression fixture: the prior clean-file rate-check uncertainty, plus a
    # controlled missing-heading variant. These are targeted, inspected fixtures.
    clean = next(file for file in load_book(source_book) if file.file_id == "F001972")
    if clean.labels.memo_defects:
        raise ValueError("the clean document fixture is no longer clean")
    negative = clean.model_dump(mode="json")
    negative["file_id"] = "VAL-DOC-MISSING"
    text, replacements = re.subn(r"\s+\d+\.\s*Cooling-off period:.*?(?=\s+\d+\.|$)", "", clean.kfs.text,
                                 flags=re.DOTALL | re.IGNORECASE)
    if replacements != 1:
        raise ValueError("cannot build the missing-disclosure fixture")
    negative["kfs"]["text"] = text
    negative["labels"]["memo_defects"] = ["disclosure_missing:cooling_off_period"]
    negative["labels"]["question_truth"]["E_disclosures_complete"] = False
    negative["labels"]["question_truth"]["E_disclosure_cooling_off_period"] = False
    return [
        ("clean_documents_prior_rate_uncertainty", clean, "DISBURSAL_CLEARED_FOR_HUMAN_SIGNOFF"),
        ("missing_cooling_off_disclosure", LoanFile.model_validate(negative), "DISBURSAL_BLOCKED"),
    ]


class BudgetedRealTransport(httpx2.AsyncBaseTransport):
    """Actual HTTPS egress with a request cap and conservative pre-request reservations."""

    def __init__(self, ledger, *, resume=False, max_requests=MAX_REQUESTS, max_usd=MAX_USD):
        self.inner = httpx2.AsyncHTTPTransport()
        self.ledger = ledger
        self.max_requests = max_requests
        self.max_usd = max_usd
        self.attempts = 0
        self.tokens = 0
        self.reported_usage_requests = 0
        self.reserved_usd = 0.0
        self.stop = False
        if resume:
            entries = [json.loads(line) for line in ledger.read_text().splitlines() if line.strip()]
            attempts = [row for row in entries if row["event"] == "attempt_reserved"]
            responses = [row for row in entries if row["event"] == "response"]
            expected = list(range(1, len(attempts) + 1))
            if (len(attempts) > self.max_requests or [row["attempt"] for row in attempts] != expected
                    or [row["attempt"] for row in responses] != expected
                    or any(row["status"] != 200 or row["model"] != MODEL
                           or not isinstance(row["input_tokens"], int)
                           or isinstance(row["input_tokens"], bool)
                           or not 0 <= row["input_tokens"] <= RESERVED_TOKENS_PER_REQUEST for row in responses)):
                raise ValueError("cannot resume an incomplete, failed or invalid paid-request ledger")
            self.attempts = len(attempts)
            self.tokens = sum(row["input_tokens"] for row in responses)
            self.reported_usage_requests = len(responses)
            self.reserved_usd = self.attempts * RESERVED_TOKENS_PER_REQUEST * USD_PER_MILLION / 1_000_000
            if self.reserved_usd > self.max_usd:
                raise ValueError("saved attempts exceed the resumed spending ceiling")

    async def handle_async_request(self, request):
        reserve = RESERVED_TOKENS_PER_REQUEST * USD_PER_MILLION / 1_000_000
        if (request.method != "POST" or request.url.scheme != "https" or request.url.host != "api.typesafe.ai"
                or request.url.path != "/v1/systemone"):
            raise ValueError("validation only permits the official inference endpoint")
        if self.stop or self.attempts >= self.max_requests or self.reserved_usd + reserve > self.max_usd:
            raise ValueError("live validation budget exhausted")
        # Avoid a large unexpected payload before any network request. The plan
        # preflight also checks every state and rubric through the normal PII gate.
        payload = await request.aread()
        if len(payload) > 64_000:
            raise ValueError("validation request exceeds the conservative payload limit")
        if json.loads(payload).get("model") != MODEL:
            raise ValueError("validation requires the pinned, price-verified model")
        self.attempts += 1
        self.reserved_usd += reserve
        with self.ledger.open("a") as handle:
            handle.write(json.dumps({"event": "attempt_reserved", "attempt": self.attempts,
                                     "reserved_usd": self.reserved_usd, "time": datetime.now(UTC).isoformat()}) + "\n")
        try:
            response = await self.inner.handle_async_request(request)
            await response.aread()
            body = json.loads(response.content)
            tokens = body.get("usage", {}).get("input_tokens")
            valid = isinstance(tokens, int) and not isinstance(tokens, bool) and 0 <= tokens <= RESERVED_TOKENS_PER_REQUEST
            if response.status_code != 200 or not valid or body.get("model") != MODEL:
                self.stop = True  # unknown usage or an error: no next request and no retry
            if valid:
                self.tokens += tokens
                self.reported_usage_requests += 1
            with self.ledger.open("a") as handle:
                handle.write(json.dumps({"event": "response", "attempt": self.attempts,
                                         "status": response.status_code, "input_tokens": tokens if valid else None,
                                         "model": body.get("model")}) + "\n")
            return response
        except BaseException:
            self.stop = True
            raise

    async def aclose(self):
        await self.inner.aclose()


def question_checks(answers, expected):
    checks = []
    for qid in ("A_fields_cohere", "C_capacity", "C_foir_within_limit", "D_closeness", "E_rate_math_correct",
                "E_disclosure_cooling_off_period"):
        if qid not in expected:
            continue
        answer = answers.get(qid, {})
        target = expected[qid]
        if target["type"] == "noul":
            prediction = answer.get("noul")
            correct = isinstance(prediction, (int, float)) and (prediction >= .5) == (target["noul"] >= .5)
            confidence = abs(2 * prediction - 1) if isinstance(prediction, (int, float)) else None
            target_value = bool(target["noul"] >= .5)
        else:
            probabilities = answer.get("probabilities", {})
            prediction = int(max(probabilities, key=probabilities.get)) if probabilities else None
            target_value = int(target["score"])
            correct = prediction == target_value
            confidence = answer.get("confidence")
        checks.append({"qid": qid, "expected": target_value, "prediction": prediction,
                       "confidence": confidence, "passed": correct})
    if "D_closeness" in expected:
        expected_doubt = next(qid for qid, answer in expected.items() if qid.startswith("D_doubt_") and answer["noul"] == 1)
        available = {qid: answer.get("noul", 0) for qid, answer in answers.items() if qid.startswith("D_doubt_")}
        prediction = max(available, key=available.get) if available else None
        checks.append({"qid": "D_top_doubt", "expected": expected_doubt, "prediction": prediction,
                       "passed": prediction == expected_doubt})
    return checks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true", help="make at most eight paid model requests")
    parser.add_argument("--resume", action="store_true", help="reuse saved responses after a reporting interruption; preserve the original total cap")
    parser.add_argument("--source-book", default="data/acceptance/book.jsonl")
    parser.add_argument("--report-dir", default="reports/policy-v2-live-validation")
    args = parser.parse_args()
    if args.resume and not args.execute:
        parser.error("--resume requires --execute")
    inputs, doc_fixtures = scenarios(), documents(args.source_book)
    # Fix expectations and gate all eight payloads BEFORE making any paid request.
    plan = []
    for name, body, outcome in inputs:
        file = build_application(ApplicationInput.model_validate(body), "PREFLIGHT")
        state, wires = _prepare_stage(file, "appraisal", "v2")
        PIIGate().check({"state": state, "questions": wires})
        plan.append({"name": name, "stage": "appraisal", "outcome": outcome, "expected_answers": rule_answers(state, wires)})
    for name, file, outcome in doc_fixtures:
        state, wires = _prepare_stage(file, "sanction_docs", "v2")
        PIIGate().check({"state": state, "questions": wires})
        plan.append({"name": name, "stage": "sanction_docs", "outcome": outcome, "expected_answers": rule_answers(state, wires)})
    maximum = MAX_REQUESTS * RESERVED_TOKENS_PER_REQUEST * USD_PER_MILLION / 1_000_000
    if not args.execute:
        print(json.dumps({"paid_calls": 0, "planned_paid_calls": len(plan), "conservative_max_usd": maximum,
                          "spending_ceiling_usd": MAX_USD, "cases": [p["name"] for p in plan]}))
        return
    runtime = load_runtime().model_copy(update={"backend": "real", "model": MODEL, "max_concurrency": 1,
                                                "policy_path": "config/policy/policy_v2.yaml"})
    output = resolve_path(args.report_dir)
    data = resolve_path("data/api-validation") / output.name
    if args.resume:
        if (output / "summary.json").exists():
            raise ValueError("completed validation cannot be resumed")
        saved_plan = json.loads((output / "plan.json").read_text())
        if saved_plan["cases"] != plan or saved_plan["max_paid_requests"] != MAX_REQUESTS:
            raise ValueError("resuming requires the identical preflight cases and request cap")
    else:
        output.mkdir(parents=True, exist_ok=False)  # refuses an accidental repeat of this paid validation
        data.mkdir(parents=True, exist_ok=False)
    runtime.db_path, runtime.book_path = str(data / "audit.db"), str(data / "fixtures.jsonl")
    if args.resume and saved_plan["runtime"] != runtime.model_dump():
        raise ValueError("resuming requires the identical runtime and isolated database")
    if not args.resume:
        write_book([file for _, file, _ in doc_fixtures], runtime.book_path)
        (output / "plan.json").write_text(json.dumps({"cases": plan, "runtime": runtime.model_dump(),
                                                 "max_paid_requests": MAX_REQUESTS, "ceiling_usd": MAX_USD,
                                                 "conservative_max_usd": maximum}, indent=2) + "\n")
    transport = BudgetedRealTransport(output / "budget.jsonl", resume=args.resume)
    app = create_app(runtime, transport=transport)
    pipeline = app.state.pipeline
    submissions = ApplicationStore(resolve_path(runtime.db_path))
    results = []
    extra_checks = []
    with TestClient(app) as client:
        for index, item in enumerate(plan):
            if transport.stop:
                break
            created = item["stage"] == "appraisal"
            if created:
                before = transport.attempts
                normalized = ApplicationInput.model_validate(inputs[index][1]).model_dump()
                previous = [file for file in submissions.files() if submissions.get(file.file_id)["inputs"] == normalized]
                if args.resume and previous:
                    if len(previous) != 1:
                        raise ValueError("ambiguous application recovery")
                    file_id = previous[0].file_id
                else:
                    response = client.post("/api/v1/applications", json=inputs[index][1], headers={"Idempotency-Key": str(uuid4())})
                    response.raise_for_status()
                    file_id = response.json()["file_id"]
                extra_checks.append({"check": "creation_is_free", "case": item["name"], "passed": transport.attempts == before})
            else:
                file_id = doc_fixtures[index - len(inputs)][1].file_id
                # Synthetic authorization fixture in the isolated test database;
                # permits document-stage API validation, grants no real loan authority.
                if not pipeline.has_sanction_authorization(file_id):
                    pipeline.audit.append(event_type="HUMAN_DECISION", file_id=file_id, stage="appraisal",
                                          policy_version=pipeline.policy_version, reviewer_id="validation-fixture",
                                          human_decision="accept", policy_outcome="PROCEED_TO_SANCTIONING_AUTHORITY",
                                          detail_json={"sanction_authorized": True, "synthetic_validation_fixture": True})
            saved_outcomes = [row for row in pipeline.audit.trail(file_id)
                              if row["event_type"] == "POLICY_OUTCOME" and row["stage"] == item["stage"]]
            if args.resume and not created and saved_outcomes:
                body = json.loads(saved_outcomes[-1]["detail_json"])["decision"]
            else:
                response = client.post(f"/api/v1/files/{file_id}/score", params={"stage": item["stage"]})
                response.raise_for_status()
                body = response.json()
            event = next(row for row in reversed(pipeline.audit.trail(file_id)) if row["event_type"] in {"MODEL_CALL", "MODEL_FAILURE", "PII_BLOCK"})
            answers = json.loads(event["answers_json"]) if event["answers_json"] else {}
            result = {"case": item["name"], "file_id": file_id, "stage": item["stage"],
                      "expected_outcome": item["outcome"], "outcome": body["outcome"],
                      "outcome_passed": body["outcome"] == item["outcome"], "model_event": event["event_type"],
                      "model_version": event["model_version"], "input_tokens": event["input_tokens"],
                      "latency_ms": event["latency_ms"], "state_hash": event["state_hash"],
                      "question_checks": question_checks(answers, item["expected_answers"]) if event["event_type"] == "MODEL_CALL" else [],
                      "model_failure": json.loads(event["detail_json"] or "{}").get("failure"), "answers": answers,
                      "reasons": body["reasons"], "policy_version": event["policy_version"]}
            results.append(result)
            (output / "results.json").write_text(json.dumps(results, indent=2) + "\n")
            print(json.dumps({key: result[key] for key in ("case", "outcome", "outcome_passed", "model_version", "input_tokens")}), flush=True)
            if event["event_type"] != "MODEL_CALL":
                break  # no retries for model/network failures
            if created:
                before = transport.attempts
                for params in ({}, {"retry": "true"}):
                    cached = client.post(f"/api/v1/files/{file_id}/score", params=params)
                    cached.raise_for_status()
                    extra_checks.append({"check": "saved_result_is_cached", "case": item["name"],
                                         "passed": cached.json().get("cached") is True and transport.attempts == before})
                disallowed = client.post(f"/api/v1/files/{file_id}/score", params={"stage": "sanction_docs"})
                extra_checks.append({"check": "missing_sanction_evidence_is_rejected_without_call", "case": item["name"],
                                     "passed": disallowed.status_code == 409 and transport.attempts == before})
        integrity = asdict(pipeline.audit.verify())
        health = client.get("/api/v1/health").json()
    checks = [check for row in results for check in row["question_checks"]]
    succeeded = sum(row["model_event"] == "MODEL_CALL" for row in results)
    summary = {"kind": "bounded_real_api_smoke_validation", "model": MODEL, "policy_version": pipeline.policy_version,
               "status": "stopped_on_api_failure" if succeeded < len(results) else "completed" if len(results) == len(plan) else "incomplete",
               "paid_requests": transport.attempts, "request_cap": MAX_REQUESTS, "retries": 0,
               "reported_input_tokens": transport.tokens, "estimated_usd": transport.tokens * USD_PER_MILLION / 1_000_000,
               "requests_with_reported_usage": transport.reported_usage_requests,
               "requests_without_reported_usage": transport.attempts - transport.reported_usage_requests,
               "conservative_reserved_usd": transport.reserved_usd, "spending_ceiling_usd": MAX_USD,
               "price_source": "https://docs.typesafe.ai/models", "reported_token_price_per_million_usd": USD_PER_MILLION,
               "completed_cases": len(results), "planned_cases": len(plan),
               "successful_model_cases": succeeded, "cases_not_run": [row["name"] for row in plan[len(results):]],
               "outcome_checks_passed": sum(row["outcome_passed"] for row in results),
               "question_definition_checks": {"passed": sum(c["passed"] for c in checks), "n": len(checks)},
               "extra_checks": extra_checks, "audit": integrity, "health": health,
               "data_path": str(data), "completed_utc": datetime.now(UTC).isoformat(),
               "limits": ["Targeted smoke checks, not a representative statistical evaluation or production GO.",
                          "Synthetic document-stage authorization fixtures, not real sanction decisions.",
                          "Estimated cost covers only reported usage; any timed-out request may still be charged. The reservation includes every attempt.",
                          "Account balance was not queried; these fixtures do not estimate overall accuracy or fairness."]}
    (output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps({key: summary[key] for key in ("paid_requests", "reported_input_tokens", "estimated_usd",
                                                  "completed_cases", "outcome_checks_passed", "question_definition_checks")}), flush=True)


if __name__ == "__main__":
    main()
