# Model and test diagnosis (2026-10-01)

This records the initial diagnosis. Implemented changes and their offline results are in
[MODEL_QUALITY_FIXES.md](MODEL_QUALITY_FIXES.md); the original acceptance reports remain unchanged.

This investigation used the existing `acceptance-real-v2` metrics, replay metadata and read-only audit
database. It made **zero paid API calls**. The real model has not been re-evaluated or tuned.

The real acceptance failures concern model quality and acceptance criteria. All 6,000 requests in that
run succeeded; timeout/error fallback was zero. The earlier scheduling-timeout defect was already fixed
by threaded state preparation in `pipeline/runner.py`.

## Largest failure: module E's aggregate disclosure answer

Among the 1,600 holdout files, 316 contain memo/KFS defects and 1,284 are clean. Module E correctly flags
all 316 defective files, but marks **1,263 clean files uncertain** and passes only 21. That produces
21.0625% agreement, despite 100% defect recall.

For example, saved file `F000013` has every required heading in its redacted KFS. Its eight individual
disclosure probabilities are 0.95–0.98; memo/grid and rate checks are both 0.98. Yet
`E_disclosures_complete` is 0.63. Noul confidence is `abs(2p - 1)`, so its confidence is 0.26, below
the policy minimum 0.5. `_sanction_docs` in `policy/engine.py` blocks clearance when **any** E answer
has low confidence, including this redundant aggregate. This is the immediate source of the clean-file
uncertainty, rather than missing headings or incorrect APR calculations.

The aggregate question's ECE is 0.361; the individual heading questions' ECE is approximately 0.020–0.045.
A future version should test whether verified individual checks can replace the aggregate routing signal,
while retaining missing-answer, missing-disclosure and deterministic APR protections. This investigation
does not weaken the shipped policy or rewrite historical results.

## Some baseline-improvement requirements cannot be met

The pre-registered criterion requires two percentage points above the rules baseline:

| Module | Rules agreement | Required agreement | Can reach it? |
| --- | ---: | ---: | --- |
| A | 98.50% | 100.50% | No |
| B | 99.8125% | 101.8125% | No |
| E | 100.00% | 102.00% | No |

Those three baseline-margin checks fail even for a perfect model. Their present accuracies can still
be measured honestly. A future pre-registration needs a feasible metric or a documented decision to keep
these deterministic tasks in rules. The original thresholds and NO-GO memo remain intact.

## Other failures remain material

Module C non-borderline agreement is 73.005%, below the 85% requirement. `C_capacity` has 35 confident
wrong answers and ECE 0.0996. Module D's top-doubt accuracy is 61.375%, versus rules at 78.6875%;
`D_closeness` has 388 confident wrong answers and ECE 0.3909. Its hand-written limit rubric is being
compared with the generator's latent-risk labels, which incorporate several interacting risk factors;
the rubric and synthetic truth are different decision functions, in addition to model errors.

The fairness checks report 16 unexplained failing groups and miss all three engineered disparities.
All 16 failing groups outside disparity subsets include `CALIBRATION_IN_LARGE`; six also include
`GROUP_ECE` and five `EQUAL_OPPORTUNITY`. `_sanction_probability` uses the normalized appraisal composite
as a probability proxy. That ordinal score has not been calibrated as a sanction probability, so its
calibration-in-large gap needs cautious interpretation. This caveat does not remove the other parity
breaches or prove adequate disparity-test power. The lending evaluation remains **NO-GO**.

## Separate local unit-test failure, fixed

The initial offline suite had 2,403 passes and one failure:
`test_network_killed_mid_batch_leaves_every_file_with_complete_audit`.
Its assertion accepted either a failed call with a human queue or a successful call with pricing.
A request already in flight when the test kills the network can successfully return an advisory outcome
that needs human review, producing `MODEL_CALL`, `POLICY_OUTCOME`, `QUEUED` without `PRICING`.
That is valid behavior.

The test now checks the existing ordered audit protocol with `trail_complete` and requires queue/pricing
events according to each actual policy decision. It retains audit-chain verification. This corrects the
test's assumption without changing lending decisions.
