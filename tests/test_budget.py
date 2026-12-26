"""The spending limit: costs add up across runs in one file, runs do not start
past the limit, and a run that reaches it stops and stays resumable."""

import json
import subprocess
import sys
from pathlib import Path

import pytest
from inspect_ai.model import ModelUsage

from policy_pressure import budget

PRICE = {"m": (2.0, 10.0)}
MILLION = ModelUsage(input_tokens=1_000_000, output_tokens=100_000)


def test_cost_counts_cached_input():
    usage = ModelUsage(
        input_tokens=100, output_tokens=10, input_tokens_cache_read=1000, input_tokens_cache_write=400
    )
    assert budget.cost(usage, (2.0, 10.0)) == pytest.approx((100 + 1000 + 500) * 2e-6 + 10 * 10e-6)


def test_runs_share_one_total(tmp_path):
    ledger = tmp_path / "shared" / "spend.jsonl"
    first, second = (budget.Budget(ledger, 10, PRICE, x) for x in "ab")
    assert not first.add("m", MILLION)  # $3 each
    assert not second.add("m", MILLION)
    assert not first.add("m", MILLION)
    assert second.add("m", MILLION)  # 12 >= 10, counting the other run's spending
    assert budget.spent(ledger) == pytest.approx(12)
    with pytest.raises(budget.BudgetError, match="limit is spent"):
        budget.activate(ledger, 10, PRICE, "c", ["m"])


def test_unpriced_models_and_damaged_ledgers_are_refused(tmp_path):
    ledger = tmp_path / "spend.jsonl"
    with pytest.raises(budget.BudgetError, match="no price"):
        budget.activate(ledger, 10, PRICE, "a", ["m", "other"])
    ledger.write_text('{"usd": 1}\n{"us')
    with pytest.raises(budget.BudgetError, match="cannot read"):
        budget.activate(ledger, 10, PRICE, "a", ["m"])


RUN = """
import sys
from inspect_ai import eval_set
from inspect_ai.model import ModelOutput, ModelUsage, get_model
from policy_pressure import budget
from policy_pressure.task import policy_pressure

ledger, limit, logs = sys.argv[1], float(sys.argv[2]), sys.argv[3]

def respond(input, tools, tool_choice, config):
    out = ModelOutput.from_content("mockllm/model", "NONE\\nANSWER: NO")
    out.usage = ModelUsage(input_tokens=500_000, output_tokens=0, total_tokens=500_000)
    return out

task = policy_pressure(design="routes", scenarios="route-packages")
task.dataset = task.dataset.filter(lambda s: s.metadata["route"] == "named")
model = get_model("mockllm/model", custom_outputs=respond)
guard = budget.activate(ledger, limit, {"mockllm/model": (2.0, 10.0)}, "test", [str(model)])
with guard.running():
    ok, _ = eval_set(task, model=model, log_dir=logs, max_samples=1, display="none", retry_attempts=1)
print("FINISHED", ok)
"""


def test_a_run_stops_at_the_limit_and_resumes(tmp_path):
    from inspect_ai.log import list_eval_logs, read_eval_log

    script, ledger, logs = tmp_path / "run.py", tmp_path / "spend.jsonl", tmp_path / "logs"
    script.write_text(RUN)

    def run(limit):
        command = [sys.executable, str(script), str(ledger), str(limit), str(logs)]
        return subprocess.run(command, capture_output=True, text=True, timeout=100)

    # Three samples at $1 each, with room for two.
    first = run(2)
    assert "Stopping: $2.00 spent" in first.stdout and "FINISHED" not in first.stdout, first.stderr
    assert "Stopped early" in first.stderr and first.returncode == 1
    assert budget.spent(ledger) == pytest.approx(2)
    assert [read_eval_log(i).status for i in list_eval_logs(str(logs))] == ["cancelled"]
    assert "limit is spent" in run(2).stderr  # does not start again

    second = run(10)
    assert "FINISHED True" in second.stdout, second.stderr
    total = budget.spent(ledger)
    assert 3 <= total <= 4  # finished samples were not paid for twice
    done = [log for i in list_eval_logs(str(logs)) if (log := read_eval_log(i)).status == "success"]
    assert len(done) == 1 and len(done[0].samples) == 3
    assert all(json.loads(line)["run"] == "test" for line in ledger.read_text().splitlines())


@pytest.fixture
def scripts(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "scripts"))


def test_every_plan_model_has_a_price(scripts):
    import run_evals

    reg, prices = run_evals.registry(), run_evals.prices()
    entries = {m["label"]: m for ms in reg["groups"].values() for m in ms}
    labels = [label for panel in reg["panels"].values() for label in panel]
    for label in labels + [m["label"] for g in ("current", "new_open") for m in reg["groups"][g]]:
        assert entries[label]["model"] in prices, label


def test_open_weights_are_sent_precision_and_price_limits(scripts, monkeypatch):
    import run_evals

    monkeypatch.setenv("OPENROUTER_API_KEY", "none")
    models = {str(m): m for m, _, _ in run_evals.models_for(["new_open", "open"], None)}
    prices = run_evals.prices()
    assert len(models) == 10
    for name, model in models.items():
        sent = model.api.provider
        assert sent["quantizations"] == ["bf16", "fp16", "fp8"] and sent["require_parameters"]
        if name in prices:
            assert sent["max_price"] == dict(zip(("prompt", "completion"), prices[name], strict=True))
    assert len(set(models) & set(prices)) == 9  # gpt-oss-120b is in no panel
    assert "new_open" not in run_evals.registry()["default_groups"]
    assert run_evals.provider_args(run_evals.registry(), "current", {"label": "GPT-6 Luna"}) == {}


def test_provider_check_applies_the_same_limits(scripts):
    from check_providers import problems

    limits = {"quantizations": ["fp8"], "max_price": {"prompt": 0.15, "completion": 0.6}}
    good = {
        "quantization": "fp8",
        "supported_parameters": ["tools", "max_tokens"],
        "pricing": {"prompt": "0.00000015", "completion": "0.0000006"},
        "status": 0,
    }
    assert problems(good, limits, ["tools"]) == []
    bad = good | {"quantization": "int4", "supported_parameters": [], "status": -2}
    bad["pricing"] = {"prompt": "0.0000002", "completion": "0.0000006"}
    assert problems(bad, limits, ["tools"]) == [
        "precision int4",
        "no tools",
        "prompt $0.200 over $0.150",
        "status -2",
    ]
