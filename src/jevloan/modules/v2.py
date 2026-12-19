"""Versioned, literal rubrics. The historical v1 registry stays reproducible."""

import re

from jevloan.modules.a_readiness import MONTHLY_INCOME_BAND_ORDER
from jevloan.modules.base import noul_wire, score_wire, validate_wire
from jevloan.modules.c_appraisal import CAPACITY_LEVEL_BY_DSCR_BAND, CAPACITY_LEVEL_BY_FOIR_HEADROOM_BAND
from jevloan.triage_features import margins, weakness_scores

DOUBT_CATEGORIES = {
    "D_doubt_repayment_history": "repayment_history",
    "D_doubt_debt_burden": "debt_burden",
    "D_doubt_stability": "employment_or_business_stability",
    "D_doubt_income_documentation": "income_documentation",
    "D_doubt_collateral": "collateral",
    "D_doubt_thin_file": "bureau_thin_file",
}
CATEGORY_ORDER = list(DOUBT_CATEGORIES.values())


def capacity_wire() -> dict:
    names = ["over_stretched", "over_limit", "at_limit", "comfortable", "strong"]
    tables = {
        "foir_headroom": {band: {"low": level, "moderate": level, "high": max(0, level - 1)}
                          for band, level in CAPACITY_LEVEL_BY_FOIR_HEADROOM_BAND.items()},
        "dscr": {band: {"low": level, "moderate": level, "high": max(0, level - 1)}
                 for band, level in CAPACITY_LEVEL_BY_DSCR_BAND.items()},
    }
    return score_wire(
        "Which final capacity level does the lookup table assign to this file's band and volatility?",
        refer_to=["`segment`", "`obligations.foir_headroom_pts_band`", "`business.dscr_band`", "`income.volatility`"],
        focus=("For msme_business use data.dscr and business.dscr_band; otherwise use data.foir_headroom and "
               "obligations.foir_headroom_pts_band. In that row select the column named by income.volatility. "
               "The table contains FINAL levels: do not subtract again. Ignore other fields. "
               "If the band or volatility is missing or unrecognized, express uncertainty."),
        data=tables,
        levels=[{
            "level": name,
            "what": f"The selected table cell is {level}. All volatility deductions are already included.",
            "not_for": f"A selected table cell other than {level}; other dimensions do not change this cell.",
            "examples": [f"{table}, band {band}, volatility {volatility}: final level {level}"
                         for table, rows in tables.items() for band, columns in rows.items()
                         for volatility, result in columns.items() if result == level][:3],
        } for level, name in enumerate(names)],
    )


def revise_questions(wires: dict, state: dict, *, apr_tolerance_pp: float = .1) -> dict:
    if "C_capacity" in wires:
        wires["C_capacity"] = capacity_wire()
    if "A_fields_cohere" in wires:
        # Explicit bad-case lists replace a general plausibility judgement.
        instructions = wires["A_fields_cohere"]["instructions"]
        application, income = state.get("application", {}), state.get("income", {})
        declared, verified = application.get("declared_monthly_income_band"), income.get("verified_monthly_income_band")
        def position(band):
            return MONTHLY_INCOME_BAND_ORDER.index(band) if band in MONTHLY_INCOME_BAND_ORDER else None
        letter = next((document for document in state.get("documents", [])
                       if document.get("doc_type") == "employer_letter"), {})
        retirement = re.search(r"superannuation:?\s*(\d+)\s*months", str(letter.get("text", "")), re.IGNORECASE)
        instructions["data"]["comparisons"] = {
            "income": {"declared_band_position": position(declared), "verified_band_position": position(verified),
                       "maximum_declared_position_above_verified": 1},
            "tenure": {"proposed_months": application.get("tenure_months"),
                       "service_remaining_months": int(retirement.group(1)) if retirement else None,
                       "comparison_applies": retirement is not None},
            "working_life": {"age_band": application.get("applicant_age_band"),
                             "years_band": application.get("years_in_job_or_business_band")},
        }
        instructions["data"]["incompatible_age_years_pairs"] = [
            {"age": age, "years": years} for age, years in
            [("<20", "5-10y"), ("20-24", "5-10y"), ("<20", ">10y"), ("20-24", ">10y"), ("25-29", ">10y")]
        ]
        instructions["focus"] += (
            " The three comparisons are laid out side by side in data.comparisons. "
            "Income passes when declared_band_position <= verified_band_position + 1. "
            "Tenure passes when comparison_applies is false, or proposed_months <= service_remaining_months. "
            " The exact incompatible age/years pairs are also listed in data.incompatible_age_years_pairs. "
            "Return no when ANY one check fails. A clean income comparison does not override a tenure or age mismatch. "
            "Return yes only after checking all three. Do not apply any additional plausibility rules."
        )
    if "D_closeness" in wires:
        signed = {key: round(value, 6) for key, value in margins(state).items()}
        descriptions = ["minimum margin < -1", "-1 <= minimum margin < -0.3",
                        "-0.3 <= minimum margin < 0.3", "0.3 <= minimum margin < 1", "minimum margin >= 1"]
        examples = [[-2, -1.1], [-1, -.4], [-.3, 0], [.3, .9], [1, 2]]
        wires["D_closeness"] = score_wire(
            "Which level contains the smallest signed margin in data.signed_margins?",
            refer_to=["`bureau`", "`income`", "`obligations`"],
            focus=("Compare the supplied signed margins and use the smallest. Match it to exactly one interval. "
                   "Other strengths cannot offset the smallest margin. These are approximate estimates from observed "
                   "bands, including a prototype risk estimate; they are not a sanction decision or calibrated probability."),
            data={"signed_margins": signed, "estimate_version": "observed-bands-v1"},
            levels=[{"level": level["level"], "what": descriptions[i],
                     "not_for": "A minimum margin outside this interval.",
                     "examples": [f"Smallest signed margin is {example}: this level." for example in examples[i]]}
                    for i, level in enumerate(wires["D_closeness"]["criteria"])],
        )
        contributions = {key: round(value, 9) for key, value in weakness_scores(state).items()}
        for qid, category in DOUBT_CATEGORIES.items():
            if qid not in wires:
                continue
            wires[qid] = noul_wire(
                f"Does {category} have the largest contribution in data.category_contributions?",
                refer_to=["`bureau`", "`income`", "`obligations`"],
                focus=("Use the supplied category contributions, computed from observed bands on one common scale. "
                       "Pick the largest value. If values tie, the first tied category in data.tie_order wins. "
                       "Exactly one category wins; ignore absent categories. A failed limit and the largest risk "
                       "contribution are separate comparisons."),
                data={"category_contributions": contributions, "tie_order": CATEGORY_ORDER,
                      "estimate_version": "observed-bands-v1"},
                true_what=f"{category} has the largest contribution, with ties resolved by data.tie_order.",
                true_examples=[f"{category} is 1.2 and every other category is at most 0.8.",
                               f"{category} ties for largest and is first among the tied categories in data.tie_order."],
                false_what=f"Another category has a larger contribution or wins the tie before {category}.",
                false_examples=[f"{category} is 0.2 and another category is 1.1.",
                                f"{category} ties for largest but another tied category occurs earlier in data.tie_order."],
            )
    if "E_rate_math_correct" in wires:
        kfs, memo = state.get("kfs", {}), state.get("sanction_memo", {})
        stated, recomputed = kfs.get("apr_stated_pct"), kfs.get("apr_recomputed_pct")
        quoted = re.search(r"\brate\s*(\d+(?:\.\d+)?)\s*%", str(memo.get("text", "")), re.IGNORECASE)
        gap = round(abs(stated - recomputed), 9) if isinstance(stated, (int, float)) and isinstance(recomputed, (int, float)) else None
        wires["E_rate_math_correct"] = noul_wire(
            "Do BOTH rate comparisons in data pass?",
            refer_to=["`kfs.apr_stated_pct`", "`kfs.apr_recomputed_pct`", "`kfs.rate_pct`", "`sanction_memo.text`"],
            focus=("Compare data.apr_gap_pp with data.apr_tolerance_pp, then compare data.memo_rate_pct with "
                   "data.kfs_rate_pct. APR and interest rate are different quantities; never compare one with the other. "
                   "A missing comparison value cannot establish yes: express uncertainty."),
            data={"apr_gap_pp": gap, "apr_tolerance_pp": apr_tolerance_pp,
                  "memo_rate_pct": float(quoted.group(1)) if quoted else None, "kfs_rate_pct": kfs.get("rate_pct")},
            true_what="APR gap is at most the tolerance AND the memo and KFS interest rates are equal.",
            true_examples=[f"APR gap 0, tolerance {apr_tolerance_pp}; memo and KFS rates both 11.5.",
                           f"APR gap {apr_tolerance_pp}, tolerance {apr_tolerance_pp}; memo and KFS rates both 9.25."],
            false_what="APR gap exceeds the tolerance OR the memo and KFS interest rates differ.",
            false_examples=[f"APR gap {apr_tolerance_pp + .2:.3f}, tolerance {apr_tolerance_pp}; rates agree.",
                            "APR gap 0; memo rate 10.5 and KFS rate 11.25."],
        )
    for qid, wire in wires.items():
        problems = validate_wire(wire)
        if problems:
            raise ValueError(f"{qid} v2 rubric: {'; '.join(problems)}")
    return wires
