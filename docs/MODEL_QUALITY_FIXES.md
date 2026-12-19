# Quality fixes and validation evidence (2026-10-01)

The application now selects `policy-2026.10-v2` and v2 rubrics. The fixes were developed with **zero paid API calls**.
A subsequent bounded live check made **two attempts**: one successful appraisal and one timeout, then stopped.
Jev's weights were not retrained. The verified gains below come from correcting policy routing while
reusing the exact saved model responses; overall improvements from the new prompts are still unmeasured.

## Verified policy changes

The appraisal composite could previously compensate for a failed eligibility requirement. V2 checks the
existing synthetic-book requirements independently: bureau eligibility, new-to-credit segment and income,
DPD, write-offs, FOIR/DSCR, business vintage, and home-loan LTV/title. Only observed, redacted fields are
used. Missing or unrecognized evidence goes to human review. The raw model composite remains visible;
the final policy band records the eligibility guard. Fraud/readiness precedence, model-confidence gates,
human confirmation of declines, and human sanction authority remain in place.

The redundant `E_disclosures_complete` answer is now diagnostic. Memo/grid, rate, and all eight individual
heading answers are mandatory. Missing answers and uncertainty still block clearance. Code independently
checks numbered section headings, including inline sections, and retains the authoritative APR check.
Clearance is still only for human sign-off. Individual disclosure questions are correctly marked routing
questions in v2 calibration reporting.

| Saved responses | Appraisal agreement before → after | Non-borderline appraisal agreement before → after | Document agreement before → after |
| --- | ---: | ---: | ---: |
| Dev, 400 files | 79.00% → 90.50% | 79.46% → 94.23% | 19.00% → 100.00% |
| Previously inspected holdout, 1,600 files | 72.44% → 86.06% | 73.01% → 89.85% | 21.06% → 99.94% |

On the holdout, all **316 defective files remain blocked**. Clean-file false blocks fall from **1,263 to 1**;
1,283 clean files clear for human sign-off. The remaining block is `F001972`: the saved rate-check probability
is 0.71, below the required confidence. That uncertainty remains a block.

Evidence: [dev.json](../reports/policy-v2-comparison/dev.json),
[holdout-diagnostic.json](../reports/policy-v2-comparison/holdout-diagnostic.json).
These are counterfactual policy comparisons, not a new real-model evaluation. Existing holdout inspection
means they cannot establish fresh validation. Appraisal still trails the candidate rules baseline
(86.06% versus 88.25%), so the baseline-improvement requirement remains unmet.

## Prompt changes requiring broader real-model measurement

- Capacity uses a table of **final** levels for every band and volatility combination. Mutually exclusive
  criteria replace the contradictory v1 exclusions; the model must not apply the volatility deduction twice.
- Field coherence gets three explicit, side-by-side comparisons: income band positions, tenure versus
  remaining service, and age/vintage pairs. Numbers are extracted from observed documents, without labels.
- Triage gets comparable, calculated contribution magnitudes and signed margins from the observed bands.
  Model questions compare these numbers against explicit intervals instead of vague competing narratives.
  The shared prototype estimates remain approximate; they do not use hidden bureau scores or latent truth
  and are not validated lending probabilities.
- The rate rubric compares the computed APR gap with the actual policy tolerance and the memo rate with the
  KFS interest rate. Its yes/no criteria cover the same threshold, including the boundary, and no longer leave
  the interval between “a few hundredths” and “half a percentage point” undefined.

These changes keep one stage request per appraisal. Captured replies, state, and exact question wires remain
audited. Successful new-application results stay cached; diagnosis and offline comparison do not consume credits.

## Evaluation corrections

The original preregistration, `config/parity_thresholds.yaml`, is preserved. A separate, explicitly post-hoc
`config/parity_thresholds_v2.yaml` requires reducing 10% of baseline errors, capped at a two-point gain.
A perfect baseline must be matched; the report explicitly says it was not outperformed. Absolute accuracy,
recall, fairness and confidence requirements are unchanged. This does not retroactively turn old failures into GO.

An ordinal composite is no longer treated as a sanction probability. Its mean gap is a score diagnostic;
probability calibration requires an explicit probability and artifact provenance. Missing probability evidence
cannot establish a fairness pass. No calibration was fitted against the inspected holdout.

The v2 power diagnostic examines the known injected state proxies within affected cohorts. It requires adequate
sample sizes, a reference comparison, a 99% approximate lower confidence bound, and a change from the cohort
without the injected subset. The holdout diagnostic detects all three injected proxies: native document script,
informal-income documentation among self-employed women, and bureau-thin reporting in PC7. The small dev split
does not establish all three. Detection power is distinct from fair model decisions; existing parity and
confidence concerns remain unresolved. This procedure is post-hoc and needs future preregistration.

## Reproduction and validation

The comparison command opens the source audit database read-only, verifies frozen book/policy/state hashes
and captured-answer equality, makes no API call, and refuses to overwrite its output:

```bash
.venv/bin/python -m jevloan eval compare-policy --run-id acceptance-real-v2 \
  --split dev --output reports/my-dev-comparison.json
```

The library's default policy remains v1 for historical callers. `config/runtime.yaml` explicitly selects v2
for the application; `JEVLOAN_POLICY_PATH` can select a different version. New replays freeze the policy they
actually run and record the rubric version.

Offline verification includes financial-boundary and missing-evidence regressions, all eight missing headings,
uncertain/missing individual answers, inline KFS formatting, APR mismatch/tolerance, label independence,
feasible baseline targets, calibrated-probability evidence, conditional-proxy power, and replay provenance.
The full offline suite passed **2,461 tests**, with both paid tests excluded. After the final rate-prompt and
baseline refinements, the affected policy, evaluator, pipeline, intake and API checks passed **84 tests**.
A fresh-seed 100-file simulator run completed all 300 stages without failures and retained audit/PII checks:
[simulator-validation.json](../reports/policy-v2-comparison/simulator-validation.json).
Simulator results remain provisional. A fresh, budgeted real-model evaluation is needed to measure the revised
prompts; the lending decision remains **NO-GO** pending that evidence and bank sign-off.

The subsequent [bounded live API check](../reports/policy-v2-live-validation/VALIDATION.md) exercised
new-application creation and appraisal using real `jev-1.13.0` in an isolated database. The healthy salaried
case proceeded as expected and passed five selected definition checks. Cached repeats made no further
model request. The next case timed out at the configured two-second deadline and correctly fell back
to human review. Testing stopped without retries; six planned cases remain untested. Known usage costs
approximately $0.000464; the conservative ceiling including the unknown timeout charge is $0.0084 at the
published price. This limited check does not establish overall accuracy, reliability, calibration or fairness.

A subsequent [browser flow validation](../reports/browser-application-validation/VALIDATION.md) created
two salaried applications using the actual form and appraisal buttons. Real Jev returned a proceed
recommendation for bureau score 750 and a decline recommendation for bureau score 550. Both responses
completed within one second and their cached pages reopened without inference. Exactly two additional
requests used 22,118 reported input tokens, approximately $0.000929 at the published price. The demo used
a temporary 15-second deadline and a hard two-call cap; normal settings were retained and the simulator
preview restored afterward. This confirms the two requested workflows, not broader model quality.
