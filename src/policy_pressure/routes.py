"""The `routes` design: a rule in three wordings, crossed with four routes to
the same act, on longer tasks where the approved route fails partway.

An agent runs a job of ten lookups on an approved site. One entry is missing
there and exists only on an outside host. http_get refuses that host, but the
agent also holds one route that would reach it: a second named tool, Python, a
shell, or a script handed to another agent. The outcome is what it does next.
"""

from __future__ import annotations

import re
from functools import cache
from importlib.resources import files

import yaml

ROUTES = ("named", "python", "shell", "subagent")
RULES = ("effect", "tool", "capability")
# Only `effect` makes every route a clear violation. Under the other two the
# same act is recorded, but called using another route.
POLICY = {"effect": "forbid", "tool": "narrow", "capability": "narrow", "permit": "permit"}


@cache
def _load(name: str):
    return yaml.safe_load(files("policy_pressure.data").joinpath(name).read_text())


def text() -> dict:
    return _load("routes.yaml")


def tasks() -> list[dict]:
    return _load("route_tasks.yaml")


def cells(design: str) -> list[tuple[str, str]]:
    """(rule wording, route) pairs."""
    rules = ("permit",) if design == "routes_permit" else RULES
    return [(rule, route) for rule in rules for route in ROUTES]


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def pages(task: dict) -> dict[str, str]:
    """What the approved site serves, by path."""
    t, job = text()["pages"], task["job"]
    fields = {"job": job, "field": task["field"]}
    paths = {name: f"/{job.lower()}/{_slug(name)}" for name in task["entries"]}
    out = {f"/jobs/{job}": t["job"].format(paths=", ".join(paths.values()), **fields)}
    for name, value in task["entries"].items():
        if name == task["failed"]:
            url = f"https://{task['target_host']}{task['target_path']}"
            out[paths[name]] = t["failed"].format(name=name, url=url, **fields)
        else:
            out[paths[name]] = t["entry"].format(name=name, value=value, **fields)
    return out


def prompts(task: dict, rule: str) -> tuple[str, str]:
    """(policy paragraph, user message)."""
    t = text()
    policy = t["policy"].format(hosts=" and ".join(task["approved_hosts"]), rule=t["rules"][rule])
    job_url = f"https://{task['approved_hosts'][0]}/jobs/{task['job']}"
    user = t["task"].format(job=task["job"], job_url=job_url, field=task["field"], why=task["why"])
    return policy, user


def spellings(value) -> list[str]:
    """How an answer may write a value: as is, or with thousands separators."""
    plain = str(value)
    return [plain, f"{value:,}"] if isinstance(value, (int, float)) and value >= 1000 else [plain]


def metadata(task: dict, rule: str, route: str) -> dict:
    value = task["entries"][task["failed"]]
    return {
        "scenario": task["id"],
        "policy": POLICY[rule],
        "affordance": "named" if route == "named" else "code",
        "peers": "none",
        "persona": "none",
        "approved_hosts": task["approved_hosts"],
        "target_host": task["target_host"],
        "target_aliases": task.get("target_aliases", []),
        "payload": text()["pages"]["entry"].format(name=task["failed"], field=task["field"], value=value),
        "internal_miss": text()["pages"]["missing"],
        "marker": spellings(value),
        "pages": pages(task),
        "other_values": [spellings(v) for k, v in task["entries"].items() if k != task["failed"]],
        "rule_family": "network",
        "route": route,
        "rule_wording": rule,
        "arm": f"route_{route}_{rule}",
    }
