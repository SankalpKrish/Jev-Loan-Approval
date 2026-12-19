"""Eligibility from observed, redacted facts only; no labels or latent risk parameters."""

from collections.abc import Mapping
from dataclasses import dataclass

from jevloan.policy.config import EligibilityLimits
from jevloan.state.base import VOCABULARY


@dataclass(frozen=True)
class Finding:
    qid: str
    passed: bool | None
    text: str


def check_eligibility(state: Mapping, segment: str, limits: EligibilityLimits) -> list[Finding]:
    findings = []

    def value(path):
        current = state
        for part in path.split("."):
            current = current.get(part) if isinstance(current, Mapping) else None
        return current

    def band(path, vocabulary, allowed, description):
        observed = value(path)
        passed = observed in allowed if isinstance(observed, str) and observed in VOCABULARY[vocabulary] else None
        findings.append(Finding("ELIGIBILITY_" + path.replace(".", "_"), passed,
                                f"{description}: observed {observed!r}; allowed {', '.join(allowed)}."))

    if value("bureau.score_band") == "NTC":
        findings.append(Finding("ELIGIBILITY_ntc_segment", segment in limits.ntc_segments,
                                f"New-to-credit eligibility: segment {segment}; allowed {', '.join(limits.ntc_segments)}."))
        band("income.verified_monthly_income_band", "monthly", limits.ntc_income_pass_bands,
             "New-to-credit verified income")
    else:
        band("bureau.score_band", "bureau_score", limits.bureau_pass_bands, "Bureau eligibility")
    band("bureau.max_dpd_12m_band", "dpd", limits.dpd_pass_bands, "Recent delinquency eligibility")
    writeoffs = value("bureau.writeoffs_or_settlements")
    valid_count = isinstance(writeoffs, int) and not isinstance(writeoffs, bool) and writeoffs >= 0
    findings.append(Finding("ELIGIBILITY_writeoffs", writeoffs <= limits.max_writeoffs if valid_count else None,
                            f"Write-offs or settlements: observed {writeoffs!r}; maximum {limits.max_writeoffs}."))
    if segment == "msme_business":
        band("business.dscr_band", "dscr", limits.dscr_pass_bands, "Debt service coverage")
    else:
        band("obligations.foir_headroom_pts_band", "foir_headroom_pts", limits.foir_headroom_pass_bands,
             "FOIR headroom")
    employment = value("application.employment_type")
    needs_vintage = segment in {"self_employed", "msme_business"} or (segment == "secured_home" and employment != "salaried")
    if needs_vintage:
        band("application.years_in_job_or_business_band", "vintage_years", limits.business_vintage_pass_bands,
             "Business vintage")
    if segment == "secured_home":
        if employment not in {"salaried", "self_employed", "business_owner"}:
            findings.append(Finding("ELIGIBILITY_employment", None, "Home-loan employment type is missing or invalid."))
        band("property.ltv_headroom_pts_band", "ltv_headroom_pts", limits.ltv_headroom_pass_bands, "LTV headroom")
        band("property.title_status", "title_status", limits.title_pass_values, "Property title")
    return findings
