"""Serve the normal application UI with at most two real Jev requests and no retries.

Defaults to free preflight. --execute runs the browser demo on port 8000 using the
workspace's database. The 15-second demo deadline does not change runtime.yaml.
"""

import argparse
from contextlib import asynccontextmanager
from datetime import UTC, datetime
import json
import sqlite3

import uvicorn

from jevloan.api.app import create_app
from jevloan.config import load_runtime, resolve_path
from validate_live_api import BudgetedRealTransport, MODEL, RESERVED_TOKENS_PER_REQUEST, USD_PER_MILLION


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--report-dir", default="reports/browser-application-validation")
    args = parser.parse_args()
    maximum = 2 * RESERVED_TOKENS_PER_REQUEST * USD_PER_MILLION / 1_000_000
    if not args.execute:
        print(json.dumps({"paid_calls": 0, "maximum_paid_requests": 2,
                          "conservative_cost_ceiling_usd": maximum, "demo_timeout_seconds": 15}))
        return
    original = load_runtime()
    runtime = original.model_copy(update={"backend": "real", "model": MODEL, "max_concurrency": 1,
                                           "timeout_budget_s": 15, "policy_path": "config/policy/policy_v2.yaml"})
    output = resolve_path(args.report_dir)
    output.mkdir(parents=True, exist_ok=False)
    transport = BudgetedRealTransport(output / "budget.jsonl", max_requests=2, max_usd=.01)
    app = create_app(runtime, transport=transport)
    with sqlite3.connect(resolve_path(runtime.db_path)) as db:
        start_seq = db.execute("SELECT COALESCE(MAX(seq), 0) FROM audit_log").fetchone()[0]
    metadata = {"started_utc": datetime.now(UTC).isoformat(), "runtime": runtime.model_dump(),
                "normal_timeout_seconds": original.timeout_budget_s, "maximum_paid_requests": 2, "retries": 0,
                "conservative_cost_ceiling_usd": maximum, "baseline_audit_sequence": start_seq,
                "price_source": "https://docs.typesafe.ai/models"}
    (output / "runtime.json").write_text(json.dumps(metadata, indent=2) + "\n")

    def save_usage():
        metadata.update(completed_utc=datetime.now(UTC).isoformat(), paid_requests=transport.attempts,
                        reported_input_tokens=transport.tokens,
                        requests_without_reported_usage=transport.attempts - transport.reported_usage_requests,
                        estimated_usd=transport.tokens * USD_PER_MILLION / 1_000_000,
                        conservative_reserved_usd=transport.reserved_usd)
        (output / "runtime.json").write_text(json.dumps(metadata, indent=2) + "\n")

    original_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def demo_lifespan(application):
        async with original_lifespan(application):
            try:
                yield
            finally:
                # Uvicorn re-raises SIGTERM after its graceful shutdown; persist
                # usage inside lifespan rather than relying on the outer finally.
                save_usage()

    app.router.lifespan_context = demo_lifespan
    print(json.dumps({"backend": "real", "model": MODEL, "paid_request_cap": 2,
                      "conservative_cost_ceiling_usd": maximum, "demo_timeout_seconds": 15}), flush=True)
    try:
        uvicorn.run(app, host="127.0.0.1", port=8000)
    finally:
        save_usage()


if __name__ == "__main__":
    main()
