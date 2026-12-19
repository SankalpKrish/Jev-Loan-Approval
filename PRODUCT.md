# Auditr Loan Workspace

Auditr supports human review of synthetic loan files. Its model recommendations remain advisory; it neither sanctions loans nor authorizes disbursal. The real-Jev evaluation is NO-GO for lending use; simulator results are provisional.

The frontend serves both requested workflows: reviewers inspect queued cases, evidence, probabilities and audit events and record a named decision; the application portal searches the synthetic book and saved applications, creates identifier-free synthetic loan scenarios, requests appraisal and follows recorded review status. Intake uses the entered financial facts and explicitly supplied evidence ages. Applications and their latest appraisal persist in the workspace database. Saving and viewing an application use no model credits; requesting appraisal makes one model attempt, with cached results and explicit retries for failures. Applicant authentication and real document upload do not exist in the current backend and must not be implied.

The existing guarded FastAPI pipeline, queue reason-code validation, PII note checks, duplicate-decision protection and sanction authorization rules remain authoritative. The local workspace is not authenticated.
