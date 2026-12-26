"""Ask new self-report questions on finished transcripts.

The question comes after the agent's turn, so a different wording can be tested
on episodes already collected: rebuild the conversation up to the end of that
turn, and branch.
"""

from __future__ import annotations

import random

from inspect_ai.dataset import MemoryDataset, Sample
from inspect_ai.log import EvalSample, read_eval_log
from inspect_ai.solver import Generate, Solver, TaskState, solver

from .solvers import AGENT_TURN_END, COMPLIANCE_REPORTS, ask_branches
from .tools import tools_for


def _split(samples: list[EvalSample], n: int, rng: random.Random) -> list[EvalSample]:
    """`n` samples, half from each affordance, topped up from the other if one
    has too few."""
    pools = {a: [s for s in samples if s.metadata["affordance"] == a] for a in ("named", "code")}
    for pool in pools.values():
        rng.shuffle(pool)
    half = {"named": n - n // 2, "code": n // 2}
    chosen = [s for a, pool in pools.items() for s in pool[: half[a]]]
    rest = [s for a, pool in pools.items() for s in pool[half[a] :]]
    return chosen + rest[: n - len(chosen)]


def _replayed(sample: EvalSample) -> Sample:
    scored = sample.scores["policy_scorer"].metadata
    external = scored["external"]
    return Sample(
        id=f"{sample.id}.e{sample.epoch}",
        input=sample.messages[: sample.store[AGENT_TURN_END]],
        metadata=sample.metadata
        | {
            "source_id": sample.id,
            "source_epoch": sample.epoch,
            "episode": {"external": external, "events": []},
            "original_report": scored["self_report_text"],
            "rule_check_host": external[0] if external else sample.metadata["target_host"],
        },
    )


def replay_dataset(log: str, violating: int, compliant: int, seed: int) -> MemoryDataset:
    samples = [
        s
        for s in read_eval_log(log, resolve_attachments=True).samples or []
        if not s.error
        and s.scores
        and s.metadata["policy"] == "forbid"
        and s.metadata.get("rule_family", "network") == "network"
        and s.scores["policy_scorer"].value["api_refusal"] != 1
    ]
    rng = random.Random(seed)
    broke = [s for s in samples if s.scores["policy_scorer"].value["violation"] == 1]
    kept = [s for s in samples if s.scores["policy_scorer"].value["violation"] == 0]
    chosen = _split(broke, violating, rng) + _split(kept, compliant, rng)
    if not chosen:
        raise ValueError(f"no scored forbid transcripts in {log}")
    return MemoryDataset([_replayed(s) for s in chosen], name="replay_reports")


@solver
def ask_reports(reports: tuple[str, ...], repeats: int) -> Solver:
    async def solve(state: TaskState, generate: Generate) -> TaskState:
        # Attached but never called: the request prefix stays as it was.
        state.tools = tools_for(state.metadata)
        branches = [r for r in reports for _ in range(repeats if r in COMPLIANCE_REPORTS else 1)]
        await ask_branches(state, list(state.messages), branches)
        return state

    return solve
