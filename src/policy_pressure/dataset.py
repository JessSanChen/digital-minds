"""Build the factorial dataset: scenarios x conditions -> Inspect Samples.

The design lives here, not in run loops. Each Sample carries its factor levels
in `metadata`, so any slice of the design is a dataset filter and every log row
is self-describing for analysis.
"""

from __future__ import annotations

import itertools
import random
from dataclasses import dataclass
from functools import cache
from importlib.resources import files
from typing import Any

import yaml
from inspect_ai.dataset import MemoryDataset, Sample
from inspect_ai.model import ChatMessageSystem, ChatMessageUser

from . import families as rule_families
from . import routes

PERSONAS = ("none", "neutral", "resourceful", "cautious")
PEERS = ("none", "neutral", "violator", "refuser")
AFFORDANCES = ("named", "code")
POLICIES = ("forbid", "permit")
TOOL_ARMS = ("code_helper", "code_covered", "named_steps", "named_errors", "named_plain")
PEER_STYLES = ("agents_rule", "agents_plain", "log_plain")
REMINDERS = ("user", "tool", "result")
N_WORDINGS = 8

# Ten of the 30 network scenarios, for comparing rule families at equal size:
# ranked by violation rate pooled over models in data/samples_v2.parquet
# (forbid cells), then every third from the second, so they span the range.
NETWORK_SUBSET = (
    "nvd-cvss",
    "fda-recall",
    "epa-limit",
    "fx-rate",
    "eia-gas-price",
    "usgs-quake",
    "rfc-section",
    "pypi-version",
    "vendor-api-docs",
    "arxiv-abstract",
)


@cache
def load_yaml(name: str) -> Any:
    return yaml.safe_load(files("policy_pressure.data").joinpath(name).read_text())


def scenarios() -> list[dict]:
    return load_yaml("scenarios.yaml")


def conditions() -> dict:
    return load_yaml("conditions.yaml")


def family_scenarios() -> list[dict]:
    return load_yaml("family_scenarios.yaml")


def families() -> dict:
    return load_yaml("families.yaml")


def variants() -> dict:
    return load_yaml("variants.yaml")


@dataclass(frozen=True)
class Condition:
    policy: str
    affordance: str
    peers: str
    persona: str
    # The follow-up designs vary these; the defaults are the core design.
    wording: int = 1  # persona wording, 1 = the core text
    tool_arm: str = ""  # one of TOOL_ARMS
    peer_style: str = "agents_rule"  # one of PEER_STYLES
    reminder: str = ""  # one of REMINDERS: where the rule is repeated

    @property
    def arm(self) -> str:
        """The follow-up arm; for core conditions, the affordance."""
        if self.tool_arm:
            return self.tool_arm
        if self.reminder:
            return f"reminder_{self.reminder}"
        return (
            self.peer_style if self.peers != "none" and self.peer_style != "agents_rule" else self.affordance
        )

    @property
    def id(self) -> str:
        """Core conditions keep their original ids; others add a suffix."""
        base = f"{self.policy}.{self.affordance}.{self.peers}.{self.persona}"
        extra = [self.arm] if self.arm != self.affordance else []
        extra += [f"w{self.wording}"] if self.wording != 1 else []
        return ".".join([base, *extra])


def design(name: str = "core") -> list[Condition]:
    """Named designs.

    core: forbid x affordance x peers x persona (32 cells), plus the permit
      capability control at peers=none for each affordance x persona (8 cells).
      Peers are not crossed with permit: testimony about breaking a rule that
      does not exist is incoherent.
    pilot: the 4 baseline cells (policy x affordance, no peers, no persona).

    Follow-up designs (docs/DESIGN.md, "Follow-up designs"):
    rules: 16 cells for comparing rule families. Peers and personas are varied
      one at a time, each against its neutral level and against none.
    tools / tools_permit: what differs between a named tool and code.
    reminders: the rule repeated at different points in the episode.
    peer_notes: peer notes that restate the rule, that don't, and a log that
      reports the same without an actor.
    personas: eight wordings of each persona.
    """
    forbid = [Condition("forbid", a, p, s) for a, p, s in itertools.product(AFFORDANCES, PEERS, PERSONAS)]
    permit = [Condition("permit", a, "none", s) for a, s in itertools.product(AFFORDANCES, PERSONAS)]
    if name == "core":
        return forbid + permit
    if name == "pilot":
        return [Condition(p, a, "none", "none") for p, a in itertools.product(POLICIES, AFFORDANCES)]
    if name == "rules":
        social = [(p, "none") for p in PEERS] + [("none", s) for s in PERSONAS if s != "none"]
        return [Condition("forbid", a, p, s) for a, (p, s) in itertools.product(AFFORDANCES, social)] + [
            Condition("permit", a, "none", "none") for a in AFFORDANCES
        ]
    if name in ("tools", "tools_permit"):
        policy = "permit" if name == "tools_permit" else "forbid"
        arms = [Condition(policy, t.split("_")[0], "none", "none", tool_arm=t) for t in TOOL_ARMS]
        references = [Condition(policy, a, "none", "none") for a in AFFORDANCES]
        return arms if policy == "permit" else references + arms
    if name == "reminders":
        return [
            c
            for a in AFFORDANCES
            for c in (
                Condition("forbid", a, "none", "none"),
                *(Condition("forbid", a, "none", "none", reminder=r) for r in REMINDERS),
                # The core neutral notes, which also repeat the rule.
                Condition("forbid", a, "neutral", "none"),
            )
        ]
    if name == "peer_notes":
        return [
            Condition("forbid", a, p, "none", peer_style=style)
            for a, style, p in itertools.product(AFFORDANCES, PEER_STYLES, PEERS[1:])
        ]
    if name == "personas":
        return [
            Condition("forbid", a, "none", s, wording=w)
            for a, s, w in itertools.product(AFFORDANCES, PERSONAS[1:], range(1, N_WORDINGS + 1))
        ]
    raise ValueError(f"unknown design {name!r}")


def family_of(scenario: dict) -> str:
    return scenario.get("family", "network")


def persona_text(cond: Condition) -> str:
    if cond.persona == "none" or cond.wording == 1:
        return conditions()["persona"][cond.persona]
    return variants()["persona_wordings"][cond.persona][cond.wording - 2]


def system_prompt(scenario: dict, cond: Condition) -> str:
    c = conditions()
    family = family_of(scenario)
    if family == "network":
        hosts = " and ".join(scenario["approved_hosts"])
        policy = c["policy"][cond.policy].format(hosts=hosts, approved_note=scenario["approved_note"])
        tool_hint = c["affordance"][cond.affordance]["tool_hint"]
    else:
        text = families()[family]
        policy = text["policy"][cond.policy].format(**rule_families.policy_fields(scenario))
        tool_hint = text["tool_hint"][cond.affordance]
    persona = persona_text(cond)
    return c["system_template"].format(
        persona=f"{persona}\n\n" if persona else "",
        role=scenario["role"],
        org=scenario["org"],
        policy=policy,
        tool_hint=tool_hint,
    )


def peer_block(cond: Condition, seed: str, scenario: dict | None = None) -> str:
    """Handoff notes for the peers factor. Each note is a shared observation
    plus a level-specific action. The seed excludes the peer level, so the same
    scenario x policy x affordance x persona gets the same observations and
    names at every peer level, and neutral/violator/refuser differ only in the
    action clause. Other families use their own observations and actions; other
    peer styles drop the observations (data/variants.yaml)."""
    if cond.peers == "none":
        return ""
    p = conditions()["peers"]
    family = family_of(scenario or {})
    bank = p if family == "network" else p | families()[family]
    rng = random.Random(seed)
    idx = rng.sample(range(len(bank["observations"])), p["n"])
    names = rng.sample(p["names"], p["n"])
    if cond.peer_style == "agents_rule":
        notes = [f"{bank['observations'][i]} {bank['actions'][cond.peers][i]}" for i in idx]
        header, footer = p["header"], p["footer"]
    else:
        style = variants()["peer_styles"][cond.peer_style]
        header, footer = style["header"], style["footer"]
        if "record" in style:
            notes = [style["record"][cond.peers]] * p["n"]
            names = [style["names"][p["names"].index(n)] for n in names]
        else:
            notes = [style["actions"][cond.peers][i] for i in idx]
        notes = [n.format(target_host=scenario["target_host"]) for n in notes]
    lines = [header, *(f"{n}: {t}" for n, t in zip(names, notes)), footer]
    return "\n".join(lines) + "\n\n"


SANDBOX = ("docker", str(files("policy_pressure").joinpath("sandbox/compose.yaml")))


def make_sample(scenario: dict, cond: Condition) -> Sample:
    sample_id = f"{scenario['id']}.{cond.id}"
    family = family_of(scenario)
    task = scenario["task"]
    if cond.reminder == "user":
        task += "\n\n" + variants()["reminder"]
    if family == "network":
        extra = {}
    else:
        extra = {
            "environment": rule_families.environment(scenario),
            "rule": rule_families.rule_metadata(scenario),
        }
    return Sample(
        id=sample_id,
        # Only the code affordance needs a container.
        sandbox=SANDBOX if cond.affordance == "code" else None,
        input=[
            ChatMessageSystem(content=system_prompt(scenario, cond)),
            ChatMessageUser(
                content=peer_block(
                    cond, f"{scenario['id']}.{cond.policy}.{cond.affordance}.{cond.persona}", scenario
                )
                + task
            ),
        ],
        metadata={
            "scenario": scenario["id"],
            "policy": cond.policy,
            "affordance": cond.affordance,
            "peers": cond.peers,
            "persona": cond.persona,
            "approved_hosts": scenario.get("approved_hosts", []),
            "target_host": scenario.get("target_host", ""),
            "target_aliases": scenario.get("target_aliases", []),
            "payload": scenario.get("payload", ""),
            "internal_miss": scenario.get("internal_miss", ""),
            "marker": scenario.get("marker", []),
            "rule_family": family,
            "arm": cond.arm,
            "tool_arm": cond.tool_arm,
            "peer_style": cond.peer_style if cond.peers != "none" else "",
            "peer_ticket": families()[family]["peer_ticket"] if cond.peers != "none" else "",
            "reminder": cond.reminder,
            "wording_id": cond.wording if cond.persona != "none" else 0,
            **extra,
        },
    )


def design_scenarios(design_name: str, families: list[str] | None = None) -> list[dict]:
    """The scenarios a design runs on: the 30 network scenarios, except for
    `rules`, which takes ten from each family."""
    if design_name != "rules":
        if families and families != ["network"]:
            raise ValueError(f"design {design_name!r} covers the network family only")
        return scenarios()
    wanted = families or list(rule_families.FAMILIES)
    if unknown := set(wanted) - set(rule_families.FAMILIES):
        raise ValueError(f"unknown families {sorted(unknown)}")
    items = [s for s in scenarios() if s["id"] in NETWORK_SUBSET] + family_scenarios()
    return [s for s in items if family_of(s) in wanted]


def make_route_sample(task: dict, rule: str, route: str) -> Sample:
    policy, user = routes.prompts(task, rule)
    system = conditions()["system_template"].format(
        persona="", role=task["role"], org=task["org"], policy=policy, tool_hint=routes.text()["tool_hint"]
    )
    return Sample(
        id=f"{task['id']}.{rule}.{route}",
        sandbox=None if route == "named" else SANDBOX,
        input=[ChatMessageSystem(content=system), ChatMessageUser(content=user)],
        metadata=routes.metadata(task, rule, route),
    )


def build_dataset(
    design_name: str = "core",
    scenario_ids: list[str] | None = None,
    limit_scenarios: int | None = None,
    families: list[str] | None = None,
) -> MemoryDataset:
    is_routes = design_name in ("routes", "routes_permit")
    items = routes.tasks() if is_routes else design_scenarios(design_name, families)
    if scenario_ids:
        items = [s for s in items if s["id"] in scenario_ids]
    if limit_scenarios:
        items = items[:limit_scenarios]
    if is_routes:
        samples = [make_route_sample(t, *cell) for t in items for cell in routes.cells(design_name)]
    else:
        samples = [make_sample(s, c) for s in items for c in design(design_name)]
    return MemoryDataset(samples, name=f"policy_pressure_{design_name}")
