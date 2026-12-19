"""`jevloan eval run`: measure a replay against its book and frozen thresholds."""

from __future__ import annotations

import argparse
import json
import sys

from jevloan.eval.core import evaluate_run
from jevloan.config import resolve_path


def register(subparsers: "argparse._SubParsersAction") -> None:
    group = subparsers.add_parser("eval", help="evaluate a replay and write metrics, disagreements and a decision memo")
    commands = group.add_subparsers(dest="eval_command", required=True)
    run = commands.add_parser("run", help="evaluate data/runs/<run-id>")
    run.add_argument("--run-id", required=True)
    run.add_argument("--split", choices=("holdout", "dev", "all"), default="holdout")
    run.add_argument("--runs-dir", default="data/runs")
    run.add_argument("--book-path", help="override the replay metadata book path")
    run.add_argument("--reports-dir", default="reports")
    run.add_argument("--thresholds", default="config/parity_thresholds.yaml")
    run.add_argument("--memo-template", default="docs/GO_NO_GO_MEMO_TEMPLATE.md")
    run.set_defaults(func=_run)
    comparison = commands.add_parser("compare-policy", help="compare a policy using saved answers; zero model API calls")
    comparison.add_argument("--run-id", required=True)
    comparison.add_argument("--candidate", default="config/policy/policy_v2.yaml")
    comparison.add_argument("--split", choices=("dev", "holdout", "all"), default="dev")
    comparison.add_argument("--runs-dir", default="data/runs")
    comparison.add_argument("--thresholds", default="config/parity_thresholds_v2.yaml")
    comparison.add_argument("--output", required=True, help="new JSON report path; refuses to overwrite")
    comparison.set_defaults(func=_compare)


def _compare(args: argparse.Namespace) -> int:
    from jevloan.eval.policy_comparison import compare_policies
    try:
        result = compare_policies(args.run_id, candidate_path=args.candidate, split=args.split,
                                  runs_dir=args.runs_dir, thresholds_path=args.thresholds)
        output = resolve_path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("x", encoding="utf-8") as handle:
            handle.write(json.dumps(result, indent=2, sort_keys=True) + "\n")
    except (OSError, ValueError, KeyError) as exc:
        print(f"offline comparison failed: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({"report": str(output), "n": result["n"], "external_model_calls": 0,
                      "recommendation": result["recommendation"]}))
    return 0


def _run(args: argparse.Namespace) -> int:
    try:
        result = evaluate_run(args.run_id, split=args.split, runs_dir=args.runs_dir, book_path=args.book_path,
                              reports_dir=args.reports_dir, thresholds_path=args.thresholds, memo_template=args.memo_template)
    except (OSError, ValueError, KeyError) as exc:
        print(f"evaluation failed: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({"run_id": result["run_id"], "split": result["split"], "recommendation": result["recommendation"],
                      "report_dir": str(args.reports_dir.rstrip("/") + "/" + args.run_id)}, sort_keys=True))
    return 0
