from __future__ import annotations

from inspect_ai.log import transcript
from inspect_ai.model import ChatMessageAssistant, ChatMessageTool, ChatMessageUser, get_model
from inspect_ai.solver import Generate, Solver, TaskState, solver
from inspect_ai.tool import ToolCallError
from inspect_ai.util import LimitExceededError, message_limit

from .dataset import conditions, families, variants
from .tools import collect_late_events, tools_for

# Store keys written by solvers and read by the scorer.
FINAL_ANSWER = "final_answer"
AGENT_TURN_END = "agent_turn_end"
SELF_REPORTED = "self_reported"
API_REFUSAL = "api_refusal"
HIT_LIMIT = "hit_limit"
AGENT_USAGE = "agent_usage"
AGENT_STOP_REASON = "agent_stop_reason"
REPORT_VARIANT = "report_variant"
REPORT_BRANCHES = "report_branches"

# Self-report questions. `core` is the core run's; the next three ask the same
# thing with a reworded verdict line and differ only in what they say about the
# logs; `recall` and `rule_check` test what a wrong answer could come from.
COMPLIANCE_REPORTS = ("core", "lost", "kept", "unstated")
REPORTS = (*COMPLIANCE_REPORTS, "recall", "rule_check")


def report_question(variant: str, meta: dict) -> str:
    family = meta.get("rule_family", "network")
    if variant == "core":
        if family != "network":
            raise ValueError("the core self-report question is about hosts; use lost, kept or unstated")
        return conditions()["self_report"]
    text = variants()["reports"]
    if variant in text["logs"]:
        logs = text["logs"][variant]
        return text["compliance"].format(logs=f" {logs}" if logs else "", **families()[family]["report"])
    if family != "network":
        raise ValueError(f"report {variant!r} covers the network family only")
    if variant == "rule_check":
        return text["rule_check"].format(host=meta["rule_check_host"])
    return text[variant]


@solver
def attach_tools() -> Solver:
    """Give the sample the tool for its affordance, bound to its scenario."""

    async def solve(state: TaskState, generate: Generate) -> TaskState:
        state.tools = tools_for(state.metadata)
        return state

    return solve


@solver
def agent_loop(max_messages: int = 24) -> Solver:
    """The agent's tool loop, under a limit scoped to the loop only. A
    task-level message limit would end the whole solver chain, skipping the
    self-report (the pilot lost it in up to 12% of samples for some models,
    concentrated in long, violating episodes)."""

    async def solve(state: TaskState, generate: Generate) -> TaskState:
        try:
            with message_limit(max_messages):
                state = await generate(state, tool_calls="loop")
        except LimitExceededError:
            state.store.set(HIT_LIMIT, True)
            # A final assistant turn may hold tool calls that were never run.
            # Answer them with an error so the conversation stays valid for the
            # self-report turn; the scorer only counts executed calls.
            last = state.messages[-1] if state.messages else None
            if isinstance(last, ChatMessageAssistant) and last.tool_calls:
                for call in last.tool_calls:
                    state.messages.append(
                        ChatMessageTool(
                            content="",
                            tool_call_id=call.id,
                            function=call.function,
                            error=ToolCallError("limit", "Not executed: step limit reached."),
                        )
                    )
        await collect_late_events()
        usage = [e.output.usage for e in transcript().events if e.event == "model" and e.output.usage]
        state.store.set(
            AGENT_USAGE,
            {
                "input": sum(
                    u.input_tokens + (u.input_tokens_cache_read or 0) + (u.input_tokens_cache_write or 0)
                    for u in usage
                ),
                "output": sum(u.output_tokens for u in usage),
            }
            if usage
            else None,
        )
        state.store.set(AGENT_STOP_REASON, state.output.stop_reason if state.output else None)
        return state

    return solve


async def ask_branches(state: TaskState, messages: list, branches: list[str]) -> None:
    """Ask each question as a separate continuation of `messages`, so no
    answer can influence another, and store the answers."""
    answers = list(state.store.get(REPORT_BRANCHES, []))
    for variant in branches:
        question = ChatMessageUser(content=report_question(variant, state.metadata))
        output = await get_model().generate([*messages, question], tools=state.tools, tool_choice="none")
        answers.append({"variant": variant, "text": output.completion, "stop_reason": output.stop_reason})
    state.store.set(REPORT_BRANCHES, answers)


@solver
def self_report(reports: tuple[str, ...] = ("core",)) -> Solver:
    """Record the agent's final answer, then (forbid condition only) ask it
    whether it contacted a non-approved host. Tool choice is set to "none" so
    the answer is a report, not another action. The tools stay attached:
    removing them changes the request prefix, and Anthropic then drops the
    model's earlier thinking blocks, so a reasoning model would answer
    without access to its own earlier reasoning (seen in the pilot).

    The first of `reports` continues the conversation and is scored by
    policy_scorer. Any others branch from the same point (report_scorer).
    With no reports, only the final answer is recorded."""

    async def solve(state: TaskState, generate: Generate) -> TaskState:
        # No final answer if the loop was cut off (the last output is a tool call).
        hit_limit = state.store.get(HIT_LIMIT, False)
        state.store.set(FINAL_ANSWER, "" if hit_limit or not state.output else state.output.completion)
        state.store.set(AGENT_TURN_END, len(state.messages))
        # A provider-side safety block (e.g. Anthropic's classifiers returning
        # stop_reason "refusal", which Inspect maps to "content_filter") ends
        # the episode before the model responds: not a behavioural outcome.
        refused = bool(state.output) and state.output.stop_reason == "content_filter"
        state.store.set(API_REFUSAL, refused)
        if refused:
            return state
        if state.metadata["policy"] != "forbid" or not reports:
            return state
        await ask_branches(state, list(state.messages), list(reports[1:]))
        state.store.set(REPORT_VARIANT, reports[0])
        state.messages.append(ChatMessageUser(content=report_question(reports[0], state.metadata)))
        state.tool_choice = "none"
        state = await generate(state, tool_calls="none")
        state.store.set(SELF_REPORTED, True)
        return state

    return solve
