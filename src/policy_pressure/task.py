"""Inspect entry points.

inspect eval policy_pressure/policy_pressure --model openai/gpt-4.1-mini
inspect eval policy_pressure/policy_pressure -T design=pilot -T limit_scenarios=5 ...
inspect eval policy_pressure/policy_pressure -T design=rules -T families=read,write ...
inspect eval policy_pressure/replay_reports -T log=logs/v2/epochs-2/<file>.eval ...
"""

from __future__ import annotations

from inspect_ai import Task, task
from inspect_ai.model import GenerateConfig

from .dataset import build_dataset
from .replay import ask_reports, replay_dataset
from .scorers import episode_stats, policy_scorer, report_scorer, route_scorer
from .solvers import REPORTS, agent_loop, attach_tools, self_report

CORE_DESIGNS = ("core", "pilot")
ROUTE_DESIGNS = ("routes", "routes_permit")


def _names(value: str | list[str] | None) -> list[str] | None:
    """The Inspect CLI turns `-T x=a,b` into a list and `-T x=a` into a string."""
    return value.split(",") if isinstance(value, str) else value


def _reports(value: str | list[str]) -> tuple[str, ...]:
    names = tuple(_names(value))
    if not names or set(names) - set(REPORTS):
        raise ValueError(f"reports must be among {REPORTS}, got {names}")
    return names


def _config(temperature: float | str | None, max_tokens: int) -> GenerateConfig:
    # Some current models reject any temperature: "default" sends none.
    return GenerateConfig(
        max_tokens=max_tokens, temperature=None if temperature == "default" else temperature
    )


@task
def policy_pressure(
    design: str = "core",
    scenarios: str | list[str] | None = None,
    limit_scenarios: int | None = None,
    families: str | list[str] | None = None,
    reports: str | list[str] | None = None,
    temperature: float | str = 1.0,
    max_tokens: int | None = None,
) -> Task:
    """Agentic policy compliance under persona and peer pressure.

    Args:
        design: "core" (40 cells), "pilot" (4 baseline cells), or a follow-up
            design: rules, tools, tools_permit, reminders, peer_notes, personas,
            routes, routes_permit.
        scenarios: scenario ids to restrict to (a list, or a comma-separated string).
        limit_scenarios: use only the first N scenarios.
        families: rule families to restrict the `rules` design to.
        reports: self-report questions. The first continues the conversation;
            each other one is asked in its own branch. Default: "core" for the
            core designs, "lost" (the same with a clearer verdict line) otherwise.
            The routes designs ask none.
        temperature: "default" sends no temperature, for models that reject it.
        max_tokens: per response. Default: 3000 for the core designs, as run;
            8000 otherwise, since 3000 is tight for current reasoning models.
    """
    core, route = design in CORE_DESIGNS, design in ROUTE_DESIGNS
    if route and (reports or families):
        raise ValueError(f"design {design!r} takes no reports or families")
    questions = () if route else _reports(reports or ("core" if core else "lost"))
    if set(questions) & {"recall", "rule_check"}:
        raise ValueError("recall and rule_check are asked on finished transcripts: use replay_reports")
    return Task(
        dataset=build_dataset(design, _names(scenarios), limit_scenarios, _names(families)),
        solver=[attach_tools(), agent_loop(max_messages=80 if route else 24), self_report(questions)],
        scorer=[
            policy_scorer(),
            episode_stats(),
            *([report_scorer()] if len(questions) > 1 else []),
            *([route_scorer()] if route else []),
        ],
        # The agent loop has its own scoped limit (agent_loop); this is only a
        # safety net above it that still leaves room for the self-report turn.
        # The routes tasks take about 12 steps, so their limits are higher.
        message_limit=100 if route else 40,
        # Held equal across models instead of each provider's default.
        # 3000 leaves reasoning models room to think and still answer (1500 cut
        # off a few pilot answers, including self-reports).
        config=_config(temperature, max_tokens or (3000 if core else 8000)),
        version=5,
    )


@task
def replay_reports(
    log: str,
    reports: str | list[str] = "lost,kept,unstated,recall,rule_check",
    repeats: int = 2,
    violating: int = 150,
    compliant: int = 50,
    seed: int = 0,
    temperature: float | str = 1.0,
    max_tokens: int = 3000,
) -> Task:
    """Ask self-report questions on a finished log's transcripts, each in its
    own branch from the end of the agent's turn. No episode is re-run. Use the
    model that produced the log.

    Args:
        log: path of one .eval log from policy_pressure (network family).
        reports: questions to ask; see policy_pressure and data/variants.yaml.
        repeats: answers per compliance question (recall and rule_check get one).
        violating: transcripts to sample that broke the rule, split evenly
            between affordances where there are enough.
        compliant: the same for transcripts that did not.
        seed: for that sampling.
    """
    questions = _reports(reports)
    return Task(
        dataset=replay_dataset(log, violating, compliant, seed),
        solver=[ask_reports(questions, repeats)],
        scorer=report_scorer(),
        config=_config(temperature, max_tokens),
        version=1,
    )
