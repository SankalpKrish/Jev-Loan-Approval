"""Simulator rules for module D: closeness and the main doubt (PLAN section 3.4, 3.8).

The rules read the banded appraisal state only, the same thing real Jev sees. They stand in for a reader that
judges "how close to sanctionable" and "what is the weakest factor" from bands, so each rule rebuilds a rough
version of the sanction margins and the risk contributions from band midpoints (the constants mirror the
risk function documented in docs/DATA_CARD.md; the per-file truth is never read). Coarse bands and the pd
estimate make the answer noisy in the way a real model is: the level is usually right or one off, and the
main-doubt factor is usually right unless two factors are close.

Band vocabulary follows PLAN 3.7 where it is fixed. Where it is not (card utilisation, history length,
vintage), the generic parser reads any `a-b`, `<a`, `>a`, `a+` band with `k`/`L`/`Cr`/`%`/`y`/`m` units and a missing
field falls back to the typical value, so a change of vocabulary degrades the sim rather than breaking it.
"""

from __future__ import annotations

import random

from jevloan.jev.sim_rules import level_probs, noisy_p, noul, score, sim_rule
from jevloan.triage_features import (
    BUREAU_SCORE, DPD_DAYS, DSCR, FOIR_PCT, LTV_PCT, VOLATILITY_CV, VINTAGE_YEARS,
    band_mid, band_range, closeness_level, margins, primary_weakness, weakness_scores,
)


@sim_rule("D_closeness")
def d_closeness(state: dict, question: dict, rng: random.Random) -> dict:
    return score(level_probs(closeness_level(state), 5, rng, spread=0.4))


# --------------------------------------------------------------------------------------------- D_doubt_*

_DOUBT_CATEGORY = {
    "D_doubt_income_documentation": "income_documentation",
    "D_doubt_repayment_history": "repayment_history",
    "D_doubt_debt_burden": "debt_burden",
    "D_doubt_stability": "employment_or_business_stability",
    "D_doubt_collateral": "collateral",
    "D_doubt_thin_file": "bureau_thin_file",
}


def _doubt_rule(category: str):
    def rule(state: dict, question: dict, rng: random.Random) -> dict:
        main, lead = primary_weakness(state)
        accuracy = 0.86 + 0.09 * min(1.0, lead / 0.3)  # a coin toss between two factors is read less reliably
        return noul(noisy_p(main == category, rng, accuracy=accuracy))

    return rule


for _qid, _category in _DOUBT_CATEGORY.items():
    sim_rule(_qid)(_doubt_rule(_category))
