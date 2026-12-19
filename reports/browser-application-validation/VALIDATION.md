# Browser creation and real Jev appraisal — 2026-10-01

**Both requested flows passed.** Each synthetic application was entered through the browser form,
saved with **Create application**, and sent to actual Jev with **Request appraisal**. No application
or model response was substituted through a direct API call or database insertion.

| Application | Bureau score | Saved advisory outcome | Real Jev response |
| --- | ---: | --- | --- |
| [APP-3E3F6FFBDAD8](http://localhost:8000/applications/APP-3E3F6FFBDAD8) | 750 | `PROCEED_TO_SANCTIONING_AUTHORITY` | `jev-1.13.0`, 11,041 input tokens, 764.1 ms |
| [APP-790F8CCCF70D](http://localhost:8000/applications/APP-790F8CCCF70D) | 550 | `DECLINE_RECOMMENDED` | `jev-1.13.0`, 11,077 input tokens, 863.8 ms |

Both are salaried personal-loan applications for ₹500,000 over 36 months at an illustrative 12% annual
rate. Verified and declared monthly income is ₹75,000; existing monthly EMI is ₹5,000. Proposed EMI
is ₹16,607 and FOIR is 28.8%. Evidence is current, identity signals are consistent, income variation
is 10%, and there are no delinquencies or write-offs. The bureau score is the only input difference.

The rejected case displays the specific eligibility failure: bureau band `<600`, below the allowed
650+ bands. The raw module-C composite of approximately 0.992 remains visible, while the independent
eligibility guard sets its assessment to fail. This confirms that favorable scores cannot compensate
for a failed mandatory bureau requirement. The case is queued for human confirmation. The other case
proceeds to a sanctioning authority. Neither action constitutes a final human loan decision.

## Proof of real model calls and credit use

The actual HTTPS provider returned HTTP 200 twice from `POST https://api.typesafe.ai/v1/systemone`.
Workspace audit entries **6** and **10** are `MODEL_CALL` records for these application IDs, recording
the returned model version, input-token usage, measured latency, redacted state hash and complete
answers. Entries **7** and **11** record the corresponding policy outcomes. The audit chain verifies.
Both pages visibly identify **Jev model · jev-1.13.0** and the token count.

Exactly **two inference attempts**, no retries, and **22,118 input tokens** were used. At the
[published Jev price](https://docs.typesafe.ai/models) of $0.042 per million input tokens, with free
output, estimated spending is **$0.000928956**, approximately **0.093 cents**. Account balance was
not queried. A hard two-request transport cap and conservative pre-request reservations bounded the
demo to **$0.0084**, below one cent, regardless of the actual reported usage.

Creating the first application left the inference ledger empty. Reopening both saved results in the
browser left the ledger at exactly two attempts and showed no appraisal button. Their real-model
results remain saved in `data/jevloan.db` and remain accessible from Applications.

The browser demo temporarily used a 15-second deadline, with no change to `config/runtime.yaml` or its
normal two-second deadline. Both actual calls finished within one second. The real server was shut
down after verification and the ordinary simulator preview restored to prevent incidental paid calls.
These two cases validate the requested workflow; they do not establish overall accuracy or fairness.

## Screenshots and evidence

![Proceeding application, bureau score 750](proceed.png)

![Decline recommendation, bureau score 550](decline.png)

Machine-readable evidence: [results.json](results.json), [summary.json](summary.json),
[budget.jsonl](budget.jsonl), [runtime.json](runtime.json).

The credit guard passed nine offline tests, including the two-call ceiling, tighter spending ceilings,
recovery preserving prior usage, timeout stopping subsequent requests, and endpoint/model restrictions.
Those tests make no paid API calls. `scripts/serve_budgeted_browser_demo.py` defaults to a free preflight;
paid execution requires `--execute` and refuses an existing report directory.
