"""Validated, identifier-free inputs for a synthetic appraisal application."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from jevloan.finance import emi
from jevloan.data.schema import LoanFile, PRODUCT_BY_SEGMENT, Segment
from jevloan.state.base import REFERENCE_YEAR


class InputModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class PropertyInput(InputModel):
    market_value_inr: int = Field(gt=0, le=1_000_000_000)
    valuation_2_inr: int = Field(gt=0, le=1_000_000_000)
    title_status: Literal["clear", "disputed", "pending_mutation"]
    legal_opinion: Literal["positive", "adverse", "pending"]


class GstInput(InputModel):
    turnover_12m_inr: int = Field(gt=0, le=10_000_000_000)
    bank_credits_12m_inr: int = Field(gt=0, le=10_000_000_000)
    filings_on_time_12m: int = Field(ge=0, le=12)
    months_filed: int = Field(ge=0, le=12)


class ApplicationInput(InputModel):
    segment: Segment
    loan_amount_inr: int = Field(gt=0, le=100_000_000)
    tenure_months: int = Field(ge=1, le=360)
    annual_rate_pct: float = Field(ge=0.01, le=60)
    employment_type: Literal["salaried", "self_employed", "business_owner"]
    age_years: int = Field(ge=18, le=80)
    years_in_job_or_business: float = Field(ge=0, le=65)
    declared_monthly_income_inr: int = Field(gt=0, le=100_000_000)
    verified_monthly_income_inr: int = Field(gt=0, le=100_000_000)
    existing_emi_inr: int = Field(ge=0, le=100_000_000)
    bureau_score: int | None = Field(ge=300, le=900)
    active_loans: int = Field(ge=0, le=100)
    max_dpd_12m: int = Field(ge=0, le=365)
    enquiries_6m: int = Field(ge=0, le=100)
    writeoffs_or_settlements: int = Field(ge=0, le=100)
    bureau_history_months: int = Field(ge=0, le=744)
    income_volatility_cv: float = Field(ge=0, le=5)
    income_history_months: int = Field(ge=0, le=744)
    income_proof_age_months: int | None = Field(ge=0, le=120)
    address_proof_age_months: int | None = Field(ge=0, le=120)
    bank_months_covered: int = Field(ge=0, le=120)
    bank_most_recent_month_age: int = Field(ge=0, le=120)
    avg_monthly_credits_inr: int = Field(ge=0, le=100_000_000)
    emi_bounces_6m: int = Field(ge=0, le=6)
    pan_aadhaar_linked: bool
    phone_vintage_months: int = Field(ge=0, le=744)
    email_domain_type: Literal["corporate", "free", "disposable"]
    address_shared_with_other_apps: int = Field(ge=0, le=100)
    bureau_history_vs_age_consistent: bool
    property: PropertyInput | None = None
    gst: GstInput | None = None

    @model_validator(mode="after")
    def coherent_segment(self):
        employment = {"salaried_personal": "salaried", "self_employed": "self_employed", "msme_business": "business_owner"}
        if self.segment in employment and self.employment_type != employment[self.segment]:
            raise ValueError("employment type must match the loan segment")
        if (self.segment == "secured_home") != (self.property is not None):
            raise ValueError("property details are required only for a home loan")
        if self.segment == "msme_business" and self.gst is None:
            raise ValueError("GST details are required for an MSME loan")
        if self.gst is not None and self.segment not in ("msme_business", "self_employed"):
            raise ValueError("GST details apply only to business loans")
        if self.years_in_job_or_business > self.age_years - 18:
            raise ValueError("job or business vintage cannot exceed the years since age 18")
        return self


def build_application(body: ApplicationInput, file_id: str) -> LoanFile:
    """Use the supplied financial facts, with fixed fictional identifiers and declared synthetic evidence.

    This is deliberately independent of the random book generator. No ground-truth credit labels, sanction
    documents or repayment history are invented. Only appraisal is available for these applications.
    """
    salaried = body.employment_type == "salaried"
    product = PRODUCT_BY_SEGMENT[body.segment]
    proposed_emi = max(1, round(emi(body.loan_amount_inr, body.annual_rate_pct, body.tenure_months)))
    name, org, pan = "Sample Borrower", "Example Employer Ltd", "ABCDE1234F"
    address, phone, account, aadhaar = "1 Sample Road", "9000000000", "12345678901234", "123456789012"
    documents = []

    def doc(kind, age, text):
        documents.append(dict(doc_id=f"{file_id}-D{len(documents)+1}", doc_type=kind, month_age=age,
                              language="en", script="latin", text=text))

    if body.income_proof_age_months is not None:
        doc("salary_slip" if salaried else "itr", body.income_proof_age_months,
            f"{'Salary slip' if salaried else 'ITR'}. {name}, PAN {pan}. "
            f"{'Employer ' + org + '. ' if salaried else ''}"
            f"Monthly income Rs. {body.verified_monthly_income_inr}; declared income Rs. {body.declared_monthly_income_inr}.")
    if body.address_proof_age_months is not None:
        doc("address_proof_utility_bill", body.address_proof_age_months,
            f"Electricity utility bill. {name}. Residence: {address}.")
    doc("pan_card_text", 0, f"PAN card. Name: {name}. PAN {pan}. DOB {REFERENCE_YEAR-body.age_years}.")
    if body.bank_months_covered:
        doc("bank_statement_header", body.bank_most_recent_month_age,
            f"Bank statement. {name}, account {account}. Covers {body.bank_months_covered} months. "
            f"Average monthly credits Rs. {body.avg_monthly_credits_inr}.")
    if body.gst is not None:
        doc("gst_return_summary", 0, f"GST returns. Turnover Rs. {body.gst.turnover_12m_inr}; "
            f"bank credits Rs. {body.gst.bank_credits_12m_inr} over 12 months.")
    if body.property is not None:
        doc("property_title", 0, f"Residential property. Title {body.property.title_status}; "
            f"legal opinion {body.property.legal_opinion}.")

    return LoanFile.model_validate({
        "file_id": file_id, "segment": body.segment,
        "applicant": {"name": name, "gender": "X", "dob_year": REFERENCE_YEAR-body.age_years,
                      "pan": pan, "aadhaar": aadhaar, "phone": phone, "email": "sample@example.invalid",
                      "address": {"line1": address, "city": "Sample City", "state": "Sample State", "pincode": "110001"},
                      "preferred_language": "en"},
        "demographics": {"gender": "X", "pincode_cluster": "PC1", "language": "en"},
        "application": {"product": product, "loan_amount_inr": body.loan_amount_inr,
                        "tenure_months": body.tenure_months, "purpose": "synthetic_appraisal",
                        "employment_type": body.employment_type,
                        "employer_name": org if salaried else None, "business_name": org if not salaried else None,
                        "years_in_job_or_business": body.years_in_job_or_business,
                        "declared_monthly_income_inr": body.declared_monthly_income_inr, "city_tier": 1},
        "bureau": {"score": body.bureau_score, "active_loans": body.active_loans, "max_dpd_12m": body.max_dpd_12m,
                   "enquiries_6m": body.enquiries_6m, "writeoffs_or_settlements": body.writeoffs_or_settlements,
                   "history_months": body.bureau_history_months},
        "income": {"verified_monthly_income_inr": body.verified_monthly_income_inr, "volatility_cv": body.income_volatility_cv,
                   "months_history": body.income_history_months, "documentation_type": "salary_slip" if salaried else "itr"},
        "obligations": {"existing_emi_inr": body.existing_emi_inr, "proposed_emi_inr": proposed_emi, "credit_card_utilization": 0},
        "bank": {"account_number": account, "months_covered": body.bank_months_covered,
                 "most_recent_month_age": body.bank_most_recent_month_age,
                 "salary_credits_months": body.bank_months_covered if salaried else None,
                 "salary_narration_employer": org if salaried else None, "avg_monthly_credits_inr": body.avg_monthly_credits_inr,
                 "emi_bounces_6m": body.emi_bounces_6m, "cash_deposit_share": 0, "min_balance_breaches_6m": 0},
        "gst": None if body.gst is None else {**body.gst.model_dump(), "gstin": "07ABCDE1234F1Z5"},
        "property": None if body.property is None else {**body.property.model_dump(), "property_type": "residential",
                    "ltv": 100 * body.loan_amount_inr / min(body.property.market_value_inr, body.property.valuation_2_inr)},
        "identity": {key: getattr(body, key) for key in ("pan_aadhaar_linked", "phone_vintage_months", "email_domain_type",
                     "address_shared_with_other_apps", "bureau_history_vs_age_consistent")},
        "documents": documents,
        "sanction_memo": {"text": "", "product": product, "ticket_band": "unavailable", "tenure_months": 0, "conditions": [], "rate_pct": 0},
        "kfs": {"text": "", "principal_inr": body.loan_amount_inr, "fees_inr": 0, "rate_pct": 0, "emi_inr": 0,
                "tenure_months": 0, "apr_stated_pct": 0, "disclosures_present": []},
        "post_disbursal": {"months": []}, "labels": {}, "meta": {"generator_version": "application-form-v1", "seed": 0},
        "pii_inventory": {"person_names": [name], "org_names": [org], "pans": [pan], "aadhaars": [aadhaar],
                          "phones": [phone], "emails": ["sample@example.invalid"], "account_numbers": [account],
                          "address_lines": [address], "pincodes": ["110001"]},
    })
