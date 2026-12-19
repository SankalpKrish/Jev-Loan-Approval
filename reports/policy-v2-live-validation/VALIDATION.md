# Bounded real API validation — 2026-10-01

**Result: partial validation; stopped at the first API failure.** The healthy salaried application
returned the expected advisory outcome from real Jev. The self-employed case exceeded the existing
two-second deadline and went to human review. No retry or further paid request was made.

The application REST endpoints ran through FastAPI's test client with the actual HTTPS Jev transport,
`jev-1.13.0`, and `policy-2026.10-v2`. The validation used an isolated database under
`data/api-validation/policy-v2-live-validation`. The normal preview remains on the simulator.

| Case | Expected advisory outcome | Observed result |
| --- | --- | --- |
| Eligible salaried applicant | Proceed to sanctioning authority | Passed; 808.6 ms, 11,041 input tokens |
| Self-employed, inconsistent declared income | Deficiency notice | API timeout at 2,001.6 ms; human review |
| Eligible MSME applicant | Proceed to sanctioning authority | Not run |
| Eligible home-loan applicant | Proceed to sanctioning authority | Not run |
| High volatility, capacity deduction | Proceed with reduced capacity score | Not run |
| Low bureau score despite strong other inputs | Decline recommended for human confirmation | Not run |
| Previously uncertain clean document-rate check | Clear for human sign-off | Not run |
| Missing cooling-off disclosure | Block disbursal | Not run |

The successful response passed all five selected rubric-definition checks: field coherence, capacity,
FOIR, triage closeness and top doubt. These compare the model with definitions fixed before execution;
they do not measure overall lending accuracy. No answer-quality score is assigned to the timeout.

Application creation made no model call. Two repeated score requests, including `retry=true`, returned
the cached successful result without additional inference. Attempting document review without sanction
evidence returned HTTP 409 without inference. The audit chain verified across all eight audit entries.
The timeout is recorded as `MODEL_FAILURE` with `failure=timeout`, followed by a human-review outcome.

## Credit protection

- Maximum allowed inference attempts: eight; actual attempts: **two**; retries: **zero**.
- The pinned model's published input price is **$0.042 per million tokens**, with free outputs:
  [TypeSafe model pricing](https://docs.typesafe.ai/models).
- Known reported usage: **11,041 tokens**, estimated **$0.000463722**.
- The timed-out request's usage and charge are unknown; cancellation can still leave a billed request.
- Each attempt reserved 100,000 tokens before network access, exceeding the documented 64k context.
  The conservative ceiling for both attempts is **$0.0084 (0.84 cents)**, below the $0.05 spending cap.
  The account balance was not queried.

A validation-reporting error after the first successful call was fixed using the response already stored
in the application cache. That request was not repeated. Recovery retained the original request budget;
the ledger refuses recovery after an attempt with unknown usage or an API failure.

## Interpretation and reproduction

This confirms one real appraisal and the cache/credit protections. It also identifies a live reliability
failure under the existing two-second deadline. A single timeout cannot establish its frequency or
distinguish provider latency from network delay. The deadline was retained so this check measures the
configured behavior. Revised prompts for inconsistent income, volatility and documents remain unvalidated.
Overall accuracy, calibration and fairness remain unestablished; the previous **NO-GO** remains in force.

Free preflight:

```bash
.venv/bin/python scripts/validate_live_api.py
```

The paid mode requires explicit `--execute`, refuses existing report directories, and stops after the
first API failure. This report is complete and cannot be resumed for further calls. Do not rerun it to
retry the timeout. Credit-guard tests use a fake transport and make no paid calls.

Evidence: [summary.json](summary.json), [results.json](results.json), [plan.json](plan.json),
[budget.jsonl](budget.jsonl).
