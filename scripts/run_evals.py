"""Run the eval across the model registry with Inspect's eval_set.

eval_set is resumable: re-running the same command skips completed
(task, model) logs and retries failed ones, so a crash or an exhausted API
quota costs nothing but a re-run.

    uv run python scripts/run_evals.py --group openai --budget 500
    uv run python scripts/run_evals.py --group open --design pilot --log-dir logs/pilot --budget 500
    uv run python scripts/run_evals.py --via-openrouter openai --budget 500   # OpenAI models via OpenRouter, rest direct
    uv run python scripts/run_evals.py --panel violators --design tools --epochs 3 --log-dir logs/tools --budget 500

Every run needs --budget: the most that all runs sharing a ledger file may spend
in total (src/policy_pressure/budget.py).
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

import yaml
from dotenv import load_dotenv
from inspect_ai import eval_set
from inspect_ai.model import get_model

from policy_pressure import budget
from policy_pressure.task import policy_pressure

ROOT = Path(__file__).resolve().parents[1]


def registry() -> dict:
    return yaml.safe_load((ROOT / "configs/models.yaml").read_text())


def price_of(reg: dict, m: dict) -> list[float] | None:
    """Dollars per million input and output tokens for a registry entry."""
    if m["label"] in reg["prices"]:
        return reg["prices"][m["label"]]
    return reg["prices"]["older_and_open"] if m["label"] in reg["panels"]["violators"] else None


def provider_args(reg: dict, group: str, m: dict) -> dict:
    """OpenRouter routing limits for open weights: precision and tool support,
    and never dearer than the price the spending limit counts."""
    if group not in reg["open_weight_groups"]:
        return {}
    provider = dict(reg["openrouter_provider"])
    if price := price_of(reg, m):
        provider["max_price"] = {"prompt": price[0], "completion": price[1]}
    return {"provider": provider}


def models_for(groups: list[str], only: list[str] | None, via_openrouter: list[str] | None = None):
    """(model, epochs, temperature) for the requested groups. Closed models in a group listed
    in `via_openrouter` are routed through OpenRouter (an empty list = all)."""
    reg = registry()
    out = []
    for g in groups:
        for m in reg["groups"][g]:
            if only and m["model"] not in only:
                continue
            name = m["model"]
            reroute = via_openrouter is not None and (not via_openrouter or g in via_openrouter)
            if reroute and "openrouter" in m:
                name = f"openrouter/{m['openrouter']}"
            # Precision/tool routing constraints apply to open weights only: closed
            # models served via OpenRouter don't report a quantization, so the
            # filter would reject every provider.
            args = provider_args(reg, g, m)
            epochs = m.get("epochs", reg.get("default_epochs", 1))
            out.append((get_model(name, **args), epochs, m.get("temperature", 1.0)))
    return out


def prices() -> dict[str, tuple[float, float]]:
    """Price by model string, in both spellings (direct and via OpenRouter)."""
    reg = registry()
    out = {}
    for models in reg["groups"].values():
        for m in models:
            if price := price_of(reg, m):
                out[m["model"]] = tuple(price)
                if "openrouter" in m:
                    out[f"openrouter/{m['openrouter']}"] = tuple(price)
    return out


def add_budget_arguments(p: argparse.ArgumentParser, required: bool = True) -> None:
    p.add_argument("--budget", type=float, required=required, help="dollars all runs on the ledger may spend")
    p.add_argument(
        "--ledger",
        default=os.environ.get("POLICY_PRESSURE_LEDGER", "logs/spend.jsonl"),
        help="spending record shared by all runs (or set POLICY_PRESSURE_LEDGER)",
    )


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--group", action="append", help="model group(s) from configs/models.yaml")
    p.add_argument("--model", action="append", help="restrict to these model strings")
    p.add_argument("--panel", help="models listed under `panels` in configs/models.yaml, by label")
    p.add_argument("--design", default="core")
    p.add_argument("--families", help="comma-separated rule families, for the `rules` design")
    p.add_argument("--reports", help="comma-separated self-report questions (see task.py)")
    p.add_argument("--limit-scenarios", type=int)
    p.add_argument("--log-dir", default="logs/v2")
    p.add_argument("--max-connections", type=int, default=24)
    p.add_argument("--max-tasks", type=int, default=4, help="models evaluated concurrently")
    p.add_argument("--epochs", type=int, help="override the registry's per-model epochs (e.g. 1 for a pilot)")
    p.add_argument(
        "--max-sandboxes",
        type=int,
        default=None,
        help="concurrent Docker containers (Inspect default: 2 x CPUs)",
    )
    p.add_argument(
        "--via-openrouter",
        nargs="*",
        metavar="GROUP",
        help="route closed models through OpenRouter: all groups, or only the ones named",
    )
    add_budget_arguments(p)
    args = p.parse_args()

    load_dotenv(ROOT / ".env")
    reg = registry()
    groups = args.group or (list(reg["groups"]) if args.panel else reg["default_groups"])
    only = args.model
    if args.panel:
        labels = reg["panels"][args.panel]
        only = [m["model"] for ms in reg["groups"].values() for m in ms if m["label"] in labels]
        only = [m for m in only if not args.model or m in args.model]
    models = models_for(groups, only, args.via_openrouter)
    try:
        guard = budget.activate(
            args.ledger,
            args.budget,
            prices(),
            f"{args.design}:{args.log_dir}",
            [str(m) for m, _, _ in models],
        )
    except budget.BudgetError as e:
        raise SystemExit(f"Not started: {e}") from e
    print(f"Spent so far: ${guard.total:.2f} of ${guard.limit:.2f} ({args.ledger})")
    # One eval_set per epoch count and temperature, each in its own subdirectory
    # (eval_set requires a consistent task configuration within a log directory).
    ok_all = True
    for epochs, temperature in sorted({(e, t) for _, e, t in models}, key=str):
        batch = [m for m, e, t in models if (e, t) == (epochs, temperature)]
        suffix = "" if temperature == 1.0 else f"-temperature-{temperature}"
        with guard.running():
            ok, _ = eval_set(
                policy_pressure(
                    design=args.design,
                    limit_scenarios=args.limit_scenarios,
                    families=args.families,
                    reports=args.reports,
                    temperature=temperature,
                ),
                model=batch,
                epochs=args.epochs or epochs,
                log_dir=f"{args.log_dir}/epochs-{args.epochs or epochs}{suffix}",
                max_connections=args.max_connections,
                max_sandboxes=args.max_sandboxes,
                max_tasks=args.max_tasks,
                retry_attempts=5,
                fail_on_error=0.05,
                display="plain",
            )
        ok_all = ok_all and ok
    print(f"Spent so far: ${guard.total:.2f} of ${guard.limit:.2f}")
    raise SystemExit(0 if ok_all else 1)


if __name__ == "__main__":
    main()
