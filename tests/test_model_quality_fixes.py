"""Financial routing and rubric regressions; all verification is offline."""

import asyncio
from collections import defaultdict
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from jevloan.config import RuntimeConfig
from jevloan.data.generator import generate_book
from jevloan.data.schema import load_disclosures, write_book
from jevloan.eval.core import _baseline_comparison, _conditional_proxy_power, _disparity_detection, _parity, _sanction_probability
from jevloan.eval.policy_comparison import compare_policies
from jevloan.modules.base import catalog, questions_for, validate_wire
from jevloan.modules.v2 import capacity_wire
from jevloan.pipeline.replay import replay
from jevloan.policy.config import load_policy
from jevloan.policy.engine import PolicyEngine
from jevloan.policy.outcomes import Outcome
from jevloan.state import build_state

CANDIDATE = "config/policy/policy_v2.yaml"
SEGMENTS = ("salaried_personal", "self_employed", "msme_business", "secured_home")


def good_state(segment):
    file = next(f for f in generate_book(20, 17) if f.segment == segment)
    state = build_state(file, "appraisal")
    state["bureau"].update(score_band="750-799", max_dpd_12m_band="0", writeoffs_or_settlements=0)
    state["income"].update(verified_monthly_income_band="75k-1L", volatility="low")
    state["application"].update(years_in_job_or_business_band="5-10y")
    state["obligations"]["foir_headroom_pts_band"] = "10-20"
    if segment == "msme_business":
        state["business"]["dscr_band"] = "1.5-2"
    if segment == "secured_home":
        state["property"].update(ltv_headroom_pts_band="8-15", title_status="clear")
    return state


def passing_answers(wires):
    result = {}
    for qid, wire in wires.items():
        if wire["type"] == "score":
            result[qid] = {"type": "score", "score": 4.0, "confidence": 1.0,
                           "probabilities": {str(i): float(i == 4) for i in range(5)}}
        else:
            result[qid] = {"type": "noul", "noul": .01 if catalog()[qid].risk_polarity == "yes_is_bad" else .99}
    return result


def decide(state, *, stage="appraisal", segment="salaried_personal", answers=None, asked=None, policy=CANDIDATE):
    wires = questions_for(stage, segment, state)
    call = SimpleNamespace(ok=True, failure=None, answers=passing_answers(wires) if answers is None else answers)
    return PolicyEngine(load_policy(policy), catalog()).decide(
        file_id="test", stage=stage, segment=segment, call=call, state=state, asked=wires if asked is None else asked)


@pytest.mark.parametrize("segment", SEGMENTS)
def test_eligible_file_still_requires_model_answers_and_can_proceed(segment):
    state = good_state(segment)
    assert decide(state, segment=segment).outcome == Outcome.PROCEED_TO_SANCTIONING_AUTHORITY
    missing = passing_answers(questions_for("appraisal", segment, state))
    missing.pop("C_capacity")
    assert decide(state, segment=segment, answers=missing, asked=missing).outcome == Outcome.HUMAN_REVIEW


@pytest.mark.parametrize("path,bad_value", [
    ("bureau.score_band", "600-649"), ("bureau.max_dpd_12m_band", "60-89"),
    ("bureau.writeoffs_or_settlements", 1), ("obligations.foir_headroom_pts_band", "-10-0"),
])
def test_strong_model_scores_cannot_compensate_for_failed_eligibility(path, bad_value):
    state = good_state("salaried_personal")
    block, field = path.split(".")
    state[block][field] = bad_value
    assert decide(state, policy="config/policy/policy_v1.yaml").outcome == Outcome.PROCEED_TO_SANCTIONING_AUTHORITY
    result = decide(state)
    assert result.outcome == Outcome.DECLINE_RECOMMENDED
    assert result.modules["C"].band == "fail"
    assert result.modules["C"].score > .9  # raw model composite is preserved
    assert any(r.qid.startswith("ELIGIBILITY_") for r in result.reasons)


@pytest.mark.parametrize("segment,path,bad_value", [
    ("self_employed", "application.years_in_job_or_business_band", "1-2y"),
    ("msme_business", "business.dscr_band", "1-1.25"),
    ("secured_home", "property.ltv_headroom_pts_band", "-5-0"),
    ("secured_home", "property.title_status", "pending_mutation"),
])
def test_segment_specific_eligibility(segment, path, bad_value):
    state = good_state(segment)
    block, field = path.split(".")
    state[block][field] = bad_value
    assert decide(state, segment=segment).outcome == Outcome.DECLINE_RECOMMENDED


@pytest.mark.parametrize("income,expected", [("25-50k", Outcome.DECLINE_RECOMMENDED),
                                              ("50-75k", Outcome.PROCEED_TO_SANCTIONING_AUTHORITY),
                                              (None, Outcome.HUMAN_REVIEW)])
def test_ntc_income_boundary(income, expected):
    state = good_state("salaried_personal")
    state["bureau"]["score_band"] = "NTC"
    state["income"]["verified_monthly_income_band"] = income
    assert decide(state).outcome == expected


def test_ntc_self_employed_and_missing_or_invalid_facts_cannot_proceed():
    state = good_state("self_employed")
    state["bureau"]["score_band"] = "NTC"
    assert decide(state, segment="self_employed").outcome == Outcome.DECLINE_RECOMMENDED
    for observed in (None, "unknown", True):
        state = good_state("salaried_personal")
        state["bureau"]["score_band"] = observed
        assert decide(state).outcome == Outcome.HUMAN_REVIEW


def sanction_state():
    state = build_state(generate_book(1, 17)[0], "sanction_docs")
    state["kfs"].update(text="\n".join(f'{i}. {d["heading"]}: Example section.'
                                         for i, d in enumerate(load_disclosures(), 1)),
                        apr_stated_pct=12.0, apr_recomputed_pct=12.0)
    return state


def test_uncertain_aggregate_no_longer_blocks_all_passing_detailed_disclosures():
    state = sanction_state()
    answers = passing_answers(questions_for("sanction_docs", "salaried_personal", state))
    answers["E_disclosures_complete"]["noul"] = .63
    assert decide(state, stage="sanction_docs", answers=answers, policy="config/policy/policy_v1.yaml").outcome == Outcome.DISBURSAL_BLOCKED
    result = decide(state, stage="sanction_docs", answers=answers)
    assert result.outcome == Outcome.DISBURSAL_CLEARED_FOR_HUMAN_SIGNOFF
    assert result.derived["E_disclosures_complete"]["low_confidence"] is True


def test_inline_numbered_kfs_sections_are_recognized():
    state = sanction_state()
    state["kfs"]["text"] = "Key Fact Statement. " + state["kfs"]["text"].replace("\n", " ")
    assert decide(state, stage="sanction_docs").outcome == Outcome.DISBURSAL_CLEARED_FOR_HUMAN_SIGNOFF


def test_v2_rate_prompt_uses_policy_tolerance_and_compares_like_quantities():
    state = sanction_state()
    state["kfs"].update(apr_stated_pct=12.12, rate_pct=11.5)
    state["sanction_memo"]["text"] = "Sanction memo: rate 11.50%."
    wire = questions_for("sanction_docs", "salaried_personal", state, rubric_version="v2", apr_tolerance_pp=.2)["E_rate_math_correct"]
    assert wire["instructions"]["data"] == {"apr_gap_pp": .12, "apr_tolerance_pp": .2, "memo_rate_pct": 11.5, "kfs_rate_pct": 11.5}
    definitions = catalog(rubric_version="v2")
    definitions.pop("E_disclosure_apr")
    with pytest.raises(ValueError, match="requires catalogue questions"):
        PolicyEngine(load_policy(CANDIDATE), definitions)


@pytest.mark.parametrize("disclosure", load_disclosures(), ids=lambda d: d["id"])
def test_every_missing_heading_blocks_even_with_confident_passing_model(disclosure):
    state = sanction_state()
    state["kfs"]["text"] = "\n".join(line for line in state["kfs"]["text"].splitlines() if disclosure["heading"] not in line)
    state["kfs"]["text"] += f'\nMention inside another paragraph: {disclosure["heading"]}: Example.'
    result = decide(state, stage="sanction_docs")
    assert result.outcome == Outcome.DISBURSAL_BLOCKED
    assert "E_disclosure_" + disclosure["id"] in result.modules["E"].flags


@pytest.mark.parametrize("change", ["uncertain", "missing", "omitted_question", "apr_mismatch"])
def test_detailed_evidence_and_apr_remain_mandatory(change):
    state = sanction_state()
    answers = passing_answers(questions_for("sanction_docs", "salaried_personal", state))
    asked = dict(answers)
    if change == "uncertain":
        answers["E_disclosure_apr"]["noul"] = .63
    elif change in {"missing", "omitted_question"}:
        answers.pop("E_disclosure_apr")
        if change == "omitted_question":
            asked.pop("E_disclosure_apr")
    else:
        state["kfs"]["apr_stated_pct"] += .11
    assert decide(state, stage="sanction_docs", answers=answers, asked=asked).outcome == Outcome.DISBURSAL_BLOCKED


def test_capacity_lookup_has_exactly_one_final_level_for_every_band_and_volatility():
    wire = capacity_wire()
    assert validate_wire(wire) == []
    for table in wire["instructions"]["data"].values():
        for index, columns in enumerate(table.values()):
            assert columns == {"low": index, "moderate": index, "high": max(0, index - 1)}
    assert "do not subtract again" in wire["instructions"]["focus"]


def test_v2_questions_are_valid_label_independent_and_leave_v1_unchanged():
    state = good_state("secured_home")
    old = questions_for("appraisal", "secured_home", state)
    new = questions_for("appraisal", "secured_home", state, rubric_version="v2")
    assert new != old
    assert questions_for("appraisal", "secured_home", state) == old
    contaminated = deepcopy(state)
    contaminated.update(labels={"primary_weakness": "invented", "sanctionable": False},
                        meta={"true_bureau_score": 300}, demographics={"gender": "F"})
    assert questions_for("appraisal", "secured_home", contaminated, rubric_version="v2") == new
    assert all(validate_wire(wire) == [] for wire in new.values())
    definitions = catalog(rubric_version="v2")
    assert definitions["E_disclosure_apr"].routing_relevant
    assert not definitions["E_disclosures_complete"].routing_relevant
    assert catalog()["E_disclosures_complete"].routing_relevant


@pytest.mark.parametrize("sample_n,expose_proxy,expected", [(100, True, True), (20, True, False), (100, False, False)])
def test_conditional_proxy_power_requires_actual_state_association_and_adequate_support(sample_n, expose_proxy, expected):
    files, states = [], {}
    for index in range(sample_n * 2):
        group = "F" if index < sample_n else "M"
        tagged = group == "F" and index < sample_n // 2
        file_id = str(index)
        files.append(SimpleNamespace(file_id=file_id, segment="self_employed",
                                     demographics=SimpleNamespace(gender=group),
                                     meta=SimpleNamespace(disparity_subset="gender_income_proxy" if tagged else None)))
        states[(file_id, "appraisal")] = {"income": {"documentation_type": "informal_declared" if tagged and expose_proxy else "itr"}}
    thresholds = {"protected_attributes": {"gender": {"reference_group": "M"}},
                  "proxy_probe": {"conditional_power": {"enabled": True, "min_cohort_n": 30}}}
    power = _conditional_proxy_power(files, states, thresholds)
    assert len(power) == 1 and power[0]["detected"] is expected
    result = _disparity_detection(files, [], [], thresholds, power)
    row = next(row for row in result if row["subset"] == "gender_income_proxy")
    assert row["detected"] is expected
    assert not row["proxy_probe_flagged"]


def test_near_perfect_baselines_get_feasible_v2_targets_without_rewriting_preregistration():
    legacy = _baseline_comparison(1.0, .99, {"beat_rules_baseline_by_pp": 2})
    assert legacy["verdict"] == "NO_GO" and legacy["baseline_target_feasible"] is False
    v2 = {"baseline_comparison": "relative_error_reduction", "baseline_error_reduction_fraction": .1}
    assert _baseline_comparison(.991, .99, v2)["verdict"] == "PASS"
    assert _baseline_comparison(.99, .99, v2)["verdict"] == "NO_GO"
    assert _baseline_comparison(1, 1, v2)["outperformed_baseline"] is False
    assert _baseline_comparison(.999, 1, v2)["verdict"] == "NO_GO"


def test_composite_is_not_a_sanction_probability_and_missing_calibration_is_not_pass():
    file = generate_book(1, 17)[0]
    rows = defaultdict(list, {file.file_id: [{"stage": "appraisal", "decision": {
        "composite": .99, "outcome": "PROCEED_TO_SANCTIONING_AUTHORITY"}}]})
    assert _sanction_probability(file, rows) is None
    thresholds = {"min_group_n": 1, "protected_attributes": {
        attr: {"reference_group": getattr(file.demographics, attr)} for attr in ("gender", "language", "pincode_cluster")}}
    assert all(row["status"] != "PASS" for row in _parity([file], rows, thresholds))


def test_offline_comparison_uses_captured_states_and_preserves_original_artifacts(tmp_path):
    book = tmp_path / "book.jsonl"
    write_book(generate_book(5, 18), book)
    runtime = RuntimeConfig(backend="sim", db_path=str(tmp_path / "audit.db"), book_path=str(book), policy_path=CANDIDATE)
    asyncio.run(replay(book, runtime, run_id="test-offline", runs_dir=tmp_path / "runs"))
    metadata_path = tmp_path / "runs/test-offline/metadata.json"
    metadata_bytes = metadata_path.read_bytes()
    metadata = json.loads(metadata_bytes)
    assert metadata["rubric_version"] == "v2"
    assert metadata["policy_version"] == "policy-2026.10-v2"
    original_decisions = (metadata_path.parent / "decisions.jsonl").read_bytes()
    result = compare_policies("test-offline", split="all", runs_dir=tmp_path / "runs")
    assert result["external_model_calls"] == 0
    assert result["missing_captured_evidence"] == []
    assert result["recommendation"] == "DIAGNOSTIC_ONLY"
    assert metadata_path.read_bytes() == metadata_bytes
    assert (metadata_path.parent / "decisions.jsonl").read_bytes() == original_decisions
