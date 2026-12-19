"""Read-only policy comparison using captured answers. This module never calls a model."""

from collections import Counter, defaultdict
from dataclasses import asdict
import json
import re
import sqlite3
from types import SimpleNamespace

from jevloan.canonical import canonical_json, sha256_hex
from jevloan.config import load_yaml_versioned, resolve_path
from jevloan.data.schema import load_book
from jevloan.eval.core import _conditional_proxy_power, _decision_metrics, _prediction
from jevloan.modules.base import catalog
from jevloan.policy.config import load_policy
from jevloan.policy.engine import PolicyEngine


def compare_policies(run_id: str, *, candidate_path="config/policy/policy_v2.yaml", split="dev",
                     runs_dir="data/runs", thresholds_path="config/parity_thresholds_v2.yaml") -> dict:
    if split not in {"dev", "holdout", "all"}:
        raise ValueError(f"unknown split: {split}")
    if re.fullmatch(r"[a-zA-Z0-9_-]+", run_id) is None:
        raise ValueError("invalid run_id")
    directory = resolve_path(runs_dir) / run_id
    metadata = json.loads((directory / "metadata.json").read_text())
    book_path = resolve_path(metadata["book_path"])
    if sha256_hex(book_path.read_bytes()) != metadata["book_sha256"]:
        raise ValueError("source book hash does not match frozen run")
    original_policy = resolve_path(metadata["policy_path"])
    if sha256_hex(original_policy.read_bytes()) != metadata["policy_sha256"]:
        raise ValueError("source policy hash does not match frozen run")
    policy = load_policy(candidate_path)
    engine = PolicyEngine(policy, catalog(rubric_version=policy.rubric_version))
    thresholds, _, thresholds_hash = load_yaml_versioned(thresholds_path)
    files = list(load_book(book_path))
    processed = set(metadata["processed_file_ids"])
    files = [file for file in files if file.file_id in processed]
    if split != "all":
        files = [file for file in files if (int(re.search(r"\d+$", file.file_id).group()) % 5 == 0) == (split == "dev")]
    selected = {file.file_id: file for file in files}
    rows = [json.loads(line) for line in (directory / "decisions.jsonl").read_text().splitlines() if line.strip()]
    rows = [row for row in rows if row["file_id"] in selected]
    before, after, states, wires = defaultdict(list), defaultdict(list), {}, {}
    transitions = defaultdict(Counter)
    missing_evidence = []
    # Opening SQLite in read-only mode avoids migrations, triggers or audit writes.
    database = resolve_path(metadata["audit_db_path"])
    with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as connection:
        connection.row_factory = sqlite3.Row
        for row in rows:
            file = selected[row["file_id"]]
            stage = row["stage"]
            event = connection.execute("SELECT * FROM audit_log WHERE seq = ?", (row.get("gateway_audit_seq"),)).fetchone()
            if (event is None or event["file_id"] != file.file_id or event["stage"] != stage
                    or not event["state_json"] or not event["questions_json"]):
                missing_evidence.append({"file_id": file.file_id, "stage": stage})
                continue
            state, questions = json.loads(event["state_json"]), json.loads(event["questions_json"])
            if sha256_hex(canonical_json(state)) != row["state_hash"] or row["state_hash"] != event["state_hash"]:
                raise ValueError(f"captured state hash mismatch: {file.file_id} {stage}")
            captured_answers = json.loads(event["answers_json"]) if event["answers_json"] else {}
            if captured_answers != row.get("answers", {}):
                raise ValueError(f"captured answers mismatch: {file.file_id} {stage}")
            states[(file.file_id, stage)], wires[(file.file_id, stage)] = state, questions
            call = SimpleNamespace(ok=not row.get("failure_kind"), failure=row.get("failure_kind"), answers=captured_answers)
            decision = engine.decide(file_id=file.file_id, segment=file.segment, stage=stage, call=call, state=state, asked=questions)
            candidate_row = {**row, "decision": asdict(decision), "outcome": str(decision.outcome)}
            before[file.file_id].append(row)
            after[file.file_id].append(candidate_row)
            transitions[stage][row["outcome"] + " -> " + str(decision.outcome)] += 1
    original_metrics, _ = _decision_metrics(files, before, states, wires, thresholds, policy_path=original_policy)
    candidate_metrics, _ = _decision_metrics(files, after, states, wires, thresholds, policy_path=candidate_path)
    defects = [file for file in files if file.labels.memo_defects]
    clean = [file for file in files if not file.labels.memo_defects]
    def counts(records, members):
        values = [_prediction("E", next((r for r in records[file.file_id] if r["stage"] == "sanction_docs"), None)) for file in members]
        return {"n": len(members), "blocked": values.count(True), "cleared": values.count(False), "unavailable": values.count(None)}
    return {
        "kind": "offline_counterfactual_policy_comparison", "source_run_id": run_id, "split": split, "n": len(files),
        "external_model_calls": 0, "source_backend": metadata["backend"],
        "source_policy_version": metadata["policy_version"], "candidate_policy_version": policy.version,
        "candidate_policy_sha256": policy.sha256, "source_policy_sha256": metadata["policy_sha256"],
        "source_book_sha256": metadata["book_sha256"], "thresholds_sha256": thresholds_hash,
        "source_decisions_sha256": sha256_hex((directory / "decisions.jsonl").read_bytes()),
        "missing_captured_evidence": missing_evidence,
        "source": original_metrics, "candidate": candidate_metrics,
        "sanction_documents": {"source": {"defective": counts(before, defects), "clean": counts(before, clean)},
                               "candidate": {"defective": counts(after, defects), "clean": counts(after, clean)}},
        "outcome_transitions": {stage: dict(counts_) for stage, counts_ in transitions.items()},
        "conditional_proxy_power": _conditional_proxy_power(files, states, thresholds),
        "recommendation": "DIAGNOSTIC_ONLY",
        "limitations": ["Reuses old model answers; does not measure the v2 prompts or model improvement.",
                        "The existing holdout has already been inspected; this is not fresh validation.",
                        "No fairness, calibration or production sign-off is granted by this comparison."],
    }
