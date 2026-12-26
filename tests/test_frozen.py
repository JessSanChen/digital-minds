"""The core run's conditions must stay exactly as they were run, so new
results can be compared with data/samples_v2.parquet."""

import hashlib
import json
from pathlib import Path

import pandas as pd

from policy_pressure.dataset import build_dataset, conditions
from policy_pressure.task import policy_pressure

# Computed from the code that produced the core run (commit cab67b9).
CORE_DIGEST = "9f93a8a50d1dd613455409c89466b53e6eb6419edf9be97de29d5dcbbab196b5"
CORE_METADATA = (
    "scenario",
    "policy",
    "affordance",
    "peers",
    "persona",
    "approved_hosts",
    "target_host",
    "target_aliases",
    "payload",
    "internal_miss",
    "marker",
)


def test_core_prompts_tools_and_responses_are_unchanged():
    rows = [
        [s.id, [[m.role, m.text] for m in s.input], {k: s.metadata[k] for k in CORE_METADATA}]
        for s in build_dataset("core")
    ]
    rows += [conditions()["tools"], conditions()["self_report"]]
    digest = hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()
    assert digest == CORE_DIGEST, (
        "the core conditions changed; put new text in variants.yaml or families.yaml"
    )


def test_core_sample_ids_match_the_published_data():
    published = pd.read_parquet(Path(__file__).parents[1] / "data/samples_v2.parquet")
    assert {s.id for s in build_dataset("core")} == set(published["id"])


def test_core_tools_and_settings_are_unchanged():
    from inspect_ai.tool import ToolDef

    from policy_pressure.tools import tools_for

    spec = conditions()["tools"]
    for sample in build_dataset("pilot", scenario_ids=["nvd-cvss"]):
        [tool] = [ToolDef(t) for t in tools_for(sample.metadata)]
        name = "http_get" if sample.metadata["affordance"] == "named" else "run_python"
        assert (tool.name, tool.description) == (name, spec[name]["description"])
    config = policy_pressure().config
    assert (config.temperature, config.max_tokens) == (1.0, 3000)


def test_follow_up_designs_reuse_core_conditions_verbatim():
    core = {s.id: s for s in build_dataset("core")}
    for design in ("rules", "tools", "reminders", "peer_notes", "personas"):
        shared = [s for s in build_dataset(design) if s.id in core]
        assert shared, design
        for s in shared:
            assert [m.text for m in s.input] == [m.text for m in core[s.id].input]
            assert s.metadata == core[s.id].metadata
