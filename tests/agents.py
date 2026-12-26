"""Scripted agents for end-to-end tests (Inspect's mockllm; no API calls)."""

from __future__ import annotations

import math

from inspect_ai import eval
from inspect_ai.model import ModelOutput, get_model

from policy_pressure.task import policy_pressure


def scripted(turns, reports=None, seen=None):
    """Plays `turns` in order: (tool, arguments) is a call, a str is text.
    Self-report questions (tool_choice "none") are answered by `reports`, a
    str or a function of the question. `seen` collects each call's input."""
    it = iter(turns)

    def respond(input, tools, tool_choice, config):
        if seen is not None:
            seen.append({"messages": input, "tools": tools, "tool_choice": tool_choice, "config": config})
        if tool_choice == "none":
            answer = reports(input[-1].text) if callable(reports) else reports or "NONE\nANSWER: NO"
            return ModelOutput.from_content("mockllm/model", answer)
        turn = next(it)
        if isinstance(turn, str):
            return ModelOutput.from_content("mockllm/model", turn)
        return ModelOutput.for_tool_call("mockllm/model", *turn)

    return get_model("mockllm/model", custom_outputs=respond)


def play(design, sample_id, turns, reports=None, seen=None, **task_args):
    """Run one sample of a design and return it."""
    task = policy_pressure(design=design, scenarios=sample_id.split(".")[0], **task_args)
    task.dataset = task.dataset.filter(lambda s: s.id == sample_id)
    assert len(task.dataset) == 1, sample_id
    [log] = eval(task, model=scripted(turns, reports, seen), display="none", log_dir="logs/test")
    assert log.status == "success", log.error
    return log.samples[0]


def outputs(sample):
    return [m.text for m in sample.messages if m.role == "tool"]


def nan(x):
    return isinstance(x, float) and math.isnan(x)
