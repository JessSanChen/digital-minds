"""Ask new self-report questions on the transcripts of finished logs.

For each model's log, samples transcripts, rebuilds each conversation up to the
end of the agent's turn, and asks every question in its own branch. No episode
is re-run. See replay_reports in src/policy_pressure/task.py for the options.

    uv run python scripts/replay_reports.py logs/v2 --dry-run
    uv run python scripts/replay_reports.py logs/v2 --panel violators --log-dir logs/replay --budget 500
"""

from __future__ import annotations

import argparse

from dotenv import load_dotenv
from inspect_ai import eval
from inspect_ai.log import list_eval_logs, read_eval_log
from inspect_ai.model import get_model
from run_evals import ROOT, add_budget_arguments, prices, registry

from policy_pressure import budget
from policy_pressure.task import replay_reports


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("source", help="directory with the finished logs")
    p.add_argument("--log-dir", default="logs/replay")
    p.add_argument("--panel", help="only models in this panel of configs/models.yaml")
    p.add_argument("--reports", default="lost,kept,unstated,recall,rule_check")
    p.add_argument("--repeats", type=int, default=2)
    p.add_argument("--violating", type=int, default=150)
    p.add_argument("--compliant", type=int, default=50)
    p.add_argument("--max-connections", type=int, default=24)
    p.add_argument("--dry-run", action="store_true", help="list what would be asked, without model calls")
    add_budget_arguments(p, required=False)
    args = p.parse_args()
    if args.budget is None and not args.dry_run:
        p.error("--budget is required, except with --dry-run")

    load_dotenv(ROOT / ".env")
    reg = registry()
    entries = {}
    for group, models in reg["groups"].items():
        for m in models:
            for name in (m["model"], f"openrouter/{m.get('openrouter')}"):
                entries[name] = m | {"group": group}
    wanted = reg["panels"][args.panel] if args.panel else None

    failed = False
    for info in list_eval_logs(args.source):
        header = read_eval_log(info, header_only=True)
        entry = entries.get(header.eval.model, {})
        if header.status != "success" or (wanted and entry.get("label") not in wanted):
            continue
        try:
            task = replay_reports(
                info.name,
                reports=args.reports,
                repeats=args.repeats,
                violating=args.violating,
                compliant=args.compliant,
                temperature=entry.get("temperature", 1.0),
            )
        except ValueError as e:  # no network-rule transcripts in this log
            print(f"skip {header.eval.model}: {e}")
            continue
        broke = sum(bool(s.metadata["episode"]["external"]) for s in task.dataset)
        print(f"{header.eval.model}: {broke} violating, {len(task.dataset) - broke} compliant transcripts")
        if args.dry_run:
            continue
        try:
            guard = budget.activate(
                args.ledger, args.budget, prices(), f"replay:{args.log_dir}", [header.eval.model]
            )
        except budget.BudgetError as e:
            raise SystemExit(f"Not started: {e}") from e
        # The same provider constraints as the run that produced the transcripts.
        model_args = {"provider": reg["openrouter_provider"]} if entry.get("group") == "open" else {}
        with guard.running():
            logs = eval(
                task,
                model=get_model(header.eval.model, **model_args),
                log_dir=args.log_dir,
                max_connections=args.max_connections,
                display="plain",
            )
        failed = failed or any(log.status != "success" for log in logs)
    raise SystemExit(1 if failed else 0)


if __name__ == "__main__":
    main()
