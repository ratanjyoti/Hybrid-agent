"""Executor loop (plan section 5.5).

One run = one model (pinned) and one conversation. Each step: checks (stop, run budget, task/session/month budgets,
context size), one model call (streamed as `message.delta`), then the tool calls (in the sandbox). The loop ends with
an `Outcome` that the orchestrator acts on (verify, reflect, escalate, replan or stop; M7).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
from collections.abc import Coroutine
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from typing import Any, Protocol

from app.agent.compaction import MASK_FILE_KEEP_CHARS, compact, mask_old_results, read_range
from app.agent.context import slim_project_context, with_rolling_cache
from app.agent.loopdetect import LoopDetector
from app.agent.schemas import FinishArgs
from app.agent.tools.runtime import ToolResult, ToolRuntime
from app.core.ids import new_id
from app.core.logging import get_logger
from app.events.writer import Coalescer, EventSink
from app.llm.budget import BudgetReached
from app.llm.client import LlmError, LlmRequest, LlmResult, ModelClient
from app.llm.tokens import TokenEstimator, count_messages
from app.llm.usage import TokenUsage
from app.registry.schema import Budget, RoutingDefaults, cache_mode

log = get_logger(__name__)

NUDGE = "Continue with tools, or call finish()."
# ADR 0037: a reply with no text and no tool call is asked again once (an executor that reasoned gets this output
# limit; the client caps it at the model's own `max_output`). A run without finish() that reasoned out ends at once
# with `empty_answer`, and its caller tries the next model.
EMPTY_RETRY_MAX_TOKENS = 32_000
EMPTY_TURN = "(no reply)"
# On screen in place of an answer that the model declined in the middle (a Claude refusal, ADR 0054).
DECLINED = "(The model declined to answer this. The agent tries again or moves on.)"
EMPTY_NOTE = (
    "Your last reply was empty: no answer and no tool call. Reply now. Keep your hidden reasoning short; "
    "only the written answer reaches the user."
)
EMPTY_ANSWER = "The model sent an empty reply twice."
EMPTY_ANSWER_REASONED = "The model wrote no answer: its output limit ran out while it was reasoning."

# ADR 0014: a cache read costs about a tenth of fresh input at every provider in the registry (Anthropic, OpenAI,
# DeepSeek), so the run's token budget counts it at that weight. Endpoints without a cache report no cache reads.
CACHE_READ_WEIGHT = 0.1
# ADR 0014: a run whose product is its final answer (the planner) is told to answer before a run budget stops it,
# instead of being stopped with nothing.
WRAP_UP_AT = Decimal("0.70")  # share of the run's token or cost budget
WRAP_UP_CALLS = 3  # model calls allowed after the note: the answer, one stray tool call, one schema repair
WRAP_UP = (
    "Stop reading now: this run's budget is almost used up. Do not call any more tools. Give your final answer from "
    "what you have found so far, in the format you were asked for."
)
NOT_RUN = "Not run: reading has stopped because the run budget is almost used up. Give your final answer now."
# ADR 0031: the executor's tests passed and no file has changed since, yet it kept checking by hand (live QA T08,
# 2026-12-13: done by step 34, then E5 at step 37 and a 27-step restart that checked it all again).
DONE_NOTE = (
    "The tests passed at step {step} and no file has changed since. If the task is done, call finish now with a "
    "summary: the system runs the full checks after finish, so more checking by hand only costs steps. If something "
    "is still missing, make that change."
)
DONE_REASON = "the tests passed and no file changed since"
# ADR 0034: the executor read for a whole run and never wrote (live 2026-12-14: MiniMax, 17 and 20 steps on a
# three-file task, researching translations and the git history, until E5 twice). In every finished live run the
# first change came by step 6.
WRITE_NOTE = (
    "You have used {steps} steps and no file has changed yet. You have read enough to start: make the change the "
    "task asks for now, then run the tests, which show what is still missing. Leave out what the task does not "
    "mention (other modules, translations, packaging, the project's history). If no change is needed, call finish "
    "and say why."
)


def green_run(tests: dict[str, Any]) -> bool:
    """A test run that passed: exit code 0, at least one test passed, none failed (ADR 0031)."""
    return (
        tests.get("exit_code") == 0
        and int(tests.get("passed") or 0) > 0
        and not int(tests.get("failed") or 0)
        and not int(tests.get("errors") or 0)
    )


def _done(state: RunState, reason: str) -> Outcome:
    log.info(
        "run.done_check", run_id=state.run_id, steps=state.steps, green_step=state.green_step, reason=reason
    )
    summary = state.final_text or f"The tests pass ({DONE_REASON})."
    return Outcome(OutcomeKind.FINISHED, summary=summary, reason=reason)


def _slim_context(state: RunState, defaults: RoutingDefaults) -> None:
    """ADR 0045: after the first file change the README and the repo map have done their job; an endpoint that caches
    nothing would bill them again on every step."""
    state.context_slimmed = True
    if not defaults.slim_context_after_change or len(state.messages) < 2:
        return
    part = state.messages[1]
    slim = slim_project_context(part["content"]) if isinstance(part.get("content"), str) else None
    if slim is None:
        return
    saved = state.estimator.text(part["content"]) - state.estimator.text(slim)
    state.messages[1] = {**part, "content": slim}
    state.context_tokens = max(0, state.context_tokens - saved)
    log.info("run.context_slimmed", run_id=state.run_id, step=state.steps, tokens_saved=saved)


def _caches_nothing(client: ModelClient, endpoint_id: str) -> bool:
    """ADR 0045: asked of the endpoint that answered this step. A run can move to another endpoint of its model, and
    one that caches would lose its cached prefix if the context changed under it."""
    try:
        _, model, ep = client.registry.endpoint(endpoint_id)
    except KeyError:
        return False
    return cache_mode(model, ep) == "none"


def budget_tokens(usage: TokenUsage) -> int:
    """The prompt tokens a call adds to the run's token budget: cache reads at their price weight (ADR 0014)."""
    return usage.input_uncached + usage.cache_write + math.ceil(usage.cache_read * CACHE_READ_WEIGHT)


class OutcomeKind(StrEnum):
    FINISHED = "finished"  # finish(done) or a final answer after the nudge
    BLOCKED = "blocked"  # finish(blocked)
    LOOP = "loop"  # E4
    BUDGET = "budget"  # run step or cost budget (E5)
    BUDGET_STOP = "budget_stop"  # task, session or month budget: stop, do not escalate
    CONTEXT = "context"  # E6
    TOOL_ERRORS = "tool_errors"  # E7
    CANCELLED = "cancelled"
    ERROR = "error"  # no model available, bad request, ...


@dataclass
class Outcome:
    kind: OutcomeKind
    summary: str = ""
    reason: str | None = None
    finish: FinishArgs | None = None
    error_code: str | None = None


@dataclass
class RunState:
    run_id: str
    session_id: str
    project_id: str
    task_id: str | None
    role: str
    model_key: str
    tier: str
    effective_window: int
    budget: Budget
    messages: list[dict[str, Any]]
    tools: list[dict[str, Any]]
    profile: str | None = None
    cost_usd: Decimal = Decimal(0)
    ref_cost_usd: Decimal = Decimal(0)
    steps: int = 0
    compacted: bool = False
    nudged: bool = False
    context_tokens: int = 0
    estimator: TokenEstimator = field(default_factory=TokenEstimator)  # corrected by each call's usage
    parse_errors: list[tuple[int, int]] = field(default_factory=list)  # (step, errors)
    last_tests: str | None = None
    final_text: str = ""
    stream_text: bool = True  # False for planner runs: their JSON goes to the plan card, not the transcript
    # ADR 0013
    caches: bool = True  # the run's endpoint caches a repeated prefix (measured per endpoint, `cache_mode`)
    mask: bool = True  # hide old tool results
    mask_keep: int | None = None  # results kept whole; None: `mask_keep_results` (the planner keeps more)
    input_tokens: int = 0  # this run's prompt tokens, cache reads weighted, for `budget.max_input_tokens`
    # ADR 0014
    wrap_up: bool = False  # near a run budget, ask for the final answer instead of stopping (planner runs)
    wrapped_at: int | None = None  # the step at which the wrap-up note was sent
    # ADR 0031: the worktree marker right after the executor's last passing test run (None: no such run, or a file
    # changed since), the step of that run, and whether the note asking for finish() was sent.
    green_marker: str | None = None
    green_step: int = 0
    done_noted: bool = False
    # ADR 0034: a file changed during this run; the note asking to start writing was sent.
    changed: bool = False
    write_noted: bool = False
    # ADR 0037: an empty reply (no text, no tool call) was asked again once; the output limit for that retry.
    empty_retried: bool = False
    max_tokens: int | None = None
    # ADR 0045: send the slim project context after the first file change (executor run, endpoint without a
    # prompt cache); whether it was sent.
    slim_context: bool = False
    context_slimmed: bool = False


class RunStore(Protocol):
    async def record_call(self, state: RunState, result: LlmResult) -> tuple[Decimal, Decimal]:
        """Store the llm_calls row and add the cost to the run, task and session. Returns the session totals."""
        ...

    async def add_assistant_message(self, state: RunState, message_id: str, text: str) -> None: ...

    async def check_budgets(self, state: RunState) -> BudgetReached | None: ...

    async def mark_unhealthy(self, endpoint_id: str, reason: str) -> None: ...


class RunCancelled(Exception):
    pass


async def cancellable[T](coro: Coroutine[Any, Any, T], cancel: asyncio.Event) -> T:
    task: asyncio.Task[T] = asyncio.create_task(coro)
    stop = asyncio.create_task(cancel.wait())
    try:
        await asyncio.wait({task, stop}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        stop.cancel()
    if task.done():
        return task.result()
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError, Exception):
        await task
    raise RunCancelled


@dataclass
class LoopDeps:
    client: ModelClient
    runtime: ToolRuntime
    events: EventSink
    store: RunStore
    cancel: asyncio.Event
    defaults: RoutingDefaults


async def _emit_error(events: EventSink, code: str, message: str, retryable: bool, **extra: Any) -> None:
    await events.emit("error", {"code": code, "message": message, "retryable": retryable, **extra})


def _parse_error_limit(state: RunState, defaults: RoutingDefaults) -> bool:
    window = defaults.tool_parse_errors_window
    recent = sum(n for s, n in state.parse_errors if s > state.steps - window.steps)
    return recent >= window.errors


def _near_budget(state: RunState) -> bool:
    """True when the next call is the last one the run budget allows, or 70 % of its tokens or cost is used."""
    b = state.budget
    if state.steps >= b.max_steps - 1:
        return True
    if b.max_usd > 0 and state.cost_usd >= b.max_usd * WRAP_UP_AT:
        return True
    return b.max_input_tokens is not None and state.input_tokens >= b.max_input_tokens * WRAP_UP_AT


def _budget_spent(state: RunState) -> str | None:
    """Why the run budget stops this run, or None. After the wrap-up note only WRAP_UP_CALLS more calls count: the
    answer is worth more than the overshoot, and the session, task and month budgets still apply."""
    b = state.budget
    if state.wrapped_at is not None:
        if state.steps - state.wrapped_at >= WRAP_UP_CALLS:
            return f"no final answer within {WRAP_UP_CALLS} calls after the wrap-up note"
        return None
    if state.steps >= b.max_steps:
        return f"step budget of {b.max_steps} reached"
    if state.cost_usd >= b.max_usd:
        return f"run cost budget of ${b.max_usd} reached"
    if b.max_input_tokens and state.input_tokens >= b.max_input_tokens:
        # Free endpoints cost USD 0, so the cost budget above never stops them (ADR 0013).
        return f"run token budget of {b.max_input_tokens:,} input tokens reached"
    return None


async def _record(deps: LoopDeps, state: RunState, result: LlmResult) -> None:
    session_cost, est_frontier = await deps.store.record_call(state, result)
    state.cost_usd += result.costs.cost_usd
    state.ref_cost_usd += result.costs.ref_cost_usd
    await deps.events.emit(
        "cost.updated",
        {
            "session_cost_usd": session_cost,
            "est_frontier_cost_usd": est_frontier,
            "run_id": state.run_id,
            "run_cost_usd": state.cost_usd,
        },
    )


async def _compact(state: RunState, deps: LoopDeps) -> bool:
    done = await compact(state.messages, deps.client, run_key=state.run_id, profile=state.profile)
    state.compacted = True
    if done is None:
        return False
    state.messages, result = done
    await _record(deps, state, result)
    state.context_tokens = state.estimator.messages(state.messages, state.tools or None)
    log.info("run.compacted", run_id=state.run_id, tokens=state.context_tokens)
    return True


async def executor_loop(state: RunState, deps: LoopDeps) -> Outcome:
    defaults = deps.defaults
    detector = LoopDetector(defaults.loop_repeat_threshold, defaults.no_progress_steps)
    marker = await deps.runtime.progress_marker()
    # A new loop on the same run follows feedback (the checks or the review failed): the executor's own passing tests
    # no longer say the work is done (ADR 0031).
    state.green_marker, state.done_noted = None, False
    done_steps = defaults.done_check_steps
    # Only runs that can write get the note (ask mode and the planner read only).
    write_steps = (
        defaults.write_note_steps if any(t["function"]["name"] == "write_file" for t in state.tools) else 0
    )
    if not state.context_tokens:
        state.context_tokens = state.estimator.messages(state.messages, state.tools or None)

    while True:
        if deps.cancel.is_set():
            return Outcome(OutcomeKind.CANCELLED, reason="stopped by the user")
        if state.wrap_up and state.wrapped_at is None and _near_budget(state):
            state.wrapped_at = state.steps
            state.messages.append({"role": "user", "content": WRAP_UP})
            log.info("run.wrap_up", run_id=state.run_id, steps=state.steps, input_tokens=state.input_tokens)
        spent = _budget_spent(state)
        if spent is not None:
            if done_steps and state.green_marker is not None:
                # The work looks done: check it instead of restarting it on a new run (E5).
                return _done(state, f"{spent}, but {DONE_REASON}")
            return Outcome(OutcomeKind.BUDGET, reason=spent)
        reached = await deps.store.check_budgets(state)
        if reached is not None:
            await _emit_error(
                deps.events,
                "budget_reached",
                str(reached),
                False,
                budget=reached.status.name,
                limit_usd=str(reached.status.limit_usd),
                spent_usd=str(reached.status.spent_usd),
            )
            return Outcome(OutcomeKind.BUDGET_STOP, reason=str(reached), error_code="budget_reached")
        if state.context_tokens > state.effective_window * defaults.compaction_at:
            if state.compacted:
                return Outcome(OutcomeKind.CONTEXT, reason="context still too large after one compaction")
            try:
                await cancellable(_compact(state, deps), deps.cancel)
            except RunCancelled:
                return Outcome(OutcomeKind.CANCELLED, reason="stopped by the user")
            except LlmError as exc:
                if exc.code == "budget_reached":  # the compaction model is a paid one (ADR 0054)
                    await _emit_error(deps.events, exc.code, exc.message, False, run_id=state.run_id)
                    return Outcome(OutcomeKind.BUDGET_STOP, reason=exc.message, error_code=exc.code)
                return Outcome(OutcomeKind.CONTEXT, reason=f"compaction failed: {exc.message}")
            detector.forget_all()  # earlier outputs are now a summary: reading again is not a repeat
            if state.context_tokens > state.effective_window * defaults.escalate_context_at:
                return Outcome(OutcomeKind.CONTEXT, reason="context too large after compaction")

        hidden: list[tuple[str, dict[str, Any]]] = []
        if state.mask and mask_old_results(
            state.messages,
            defaults.mask_keep_results if state.mask_keep is None else state.mask_keep,
            defaults.mask_batch_cached if state.caches else 1,
            hidden,
            MASK_FILE_KEEP_CHARS,
        ):
            # The stub tells the model to run the tool again if it needs the output: that is not a loop (live eval
            # T04, 2026-12-12: a re-read of a hidden file was counted as a repeat and the run was stopped).
            detector.forget(hidden)
            state.context_tokens = state.estimator.messages(state.messages, state.tools or None)

        message_id = new_id()

        streamed: list[bool] = []

        async def _delta(text: str, _mid: str = message_id, _seen: list[bool] = streamed) -> None:
            _seen.append(True)
            await deps.events.emit(
                "message.delta", {"message_id": _mid, "run_id": state.run_id, "text": text}
            )

        deltas = Coalescer(_delta)
        request = LlmRequest(
            role=state.role,
            messages=with_rolling_cache(state.messages),
            tools=state.tools or None,
            profile=state.profile,
            pin_model=state.model_key,
            run_key=state.run_id,
            max_tokens=state.max_tokens,
        )
        sent_estimate = count_messages(state.messages, state.tools or None)
        try:
            on_delta = deltas.add if state.stream_text else None
            result = await cancellable(deps.client.complete(request, on_delta=on_delta), deps.cancel)
        except RunCancelled:
            await deltas.flush()
            return Outcome(OutcomeKind.CANCELLED, reason="stopped by the user")
        except LlmError as exc:
            await deltas.flush()
            if exc.code == "context_too_long" and not state.compacted:
                try:
                    await cancellable(_compact(state, deps), deps.cancel)
                except RunCancelled:  # a Stop during this compaction is a Stop, not a context problem (E6)
                    return Outcome(OutcomeKind.CANCELLED, reason="stopped by the user")
                except LlmError as again:
                    if again.code == "budget_reached":
                        await _emit_error(deps.events, again.code, again.message, False, run_id=state.run_id)
                        return Outcome(OutcomeKind.BUDGET_STOP, reason=again.message, error_code=again.code)
                    return Outcome(OutcomeKind.CONTEXT, reason=exc.message)
                detector.forget_all()  # as after the planned compaction above
                continue
            if exc.code == "context_too_long":
                return Outcome(OutcomeKind.CONTEXT, reason=exc.message)
            await _emit_error(deps.events, exc.code, exc.message, exc.retryable, run_id=state.run_id)
            if (
                exc.code == "budget_reached"
            ):  # the model client refused a paid call (ADR 0054): stop, as above
                return Outcome(OutcomeKind.BUDGET_STOP, reason=exc.message, error_code=exc.code)
            return Outcome(OutcomeKind.ERROR, reason=exc.message, error_code=exc.code)
        await deltas.flush()

        state.steps += 1
        state.input_tokens += budget_tokens(result.usage)
        await _record(deps, state, result)
        state.estimator.observe(sent_estimate, result.usage.prompt_total)
        state.context_tokens = result.usage.prompt_total + result.usage.output_total
        state.messages.append(result.assistant_message)
        text = result.text.strip()
        if not text and streamed and result.finish_reason == "content_filter":
            # Declined in the middle: the part already on screen is not an answer (ADR 0054).
            await deps.events.emit(
                "message.completed",
                {
                    "message_id": message_id,
                    "run_id": state.run_id,
                    "text": DECLINED,
                    "model_id": result.model_key,
                },
            )
        if text:
            state.final_text = text
        if text and state.stream_text:
            await deps.store.add_assistant_message(state, message_id, text)
            await deps.events.emit(
                "message.completed",
                {
                    "message_id": message_id,
                    "run_id": state.run_id,
                    "text": text,
                    "model_id": result.model_key,
                },
            )

        if not result.tool_calls:
            has_finish = any(t["function"]["name"] == "finish" for t in state.tools)
            if not text and not has_finish and result.usage.reasoning > 0:
                # A run that answers in text (ask, planner) spent its limit on hidden reasoning (ADR 0037). Asking
                # the same model again with more room did not help live: MiniMax M3.1 Flash reasoned 8k, then 16k
                # tokens (16 minutes) and still wrote nothing. The caller moves on to the role's next model and
                # reports the error only when none answers.
                log.info(
                    "run.empty_reply", run_id=state.run_id, reasoning=result.usage.reasoning, retry=False
                )
                return Outcome(OutcomeKind.ERROR, reason=EMPTY_ANSWER_REASONED, error_code="empty_answer")
            if not text and not state.empty_retried:
                # An empty reply is not an answer (ADR 0037): ask once more. The empty turn becomes a placeholder:
                # an assistant message with no content is not valid input everywhere, and dropping it would put two
                # user messages in a row. An executor that reasoned gets room to think.
                state.empty_retried = True
                state.messages[-1] = {"role": "assistant", "content": EMPTY_TURN}
                if result.usage.reasoning > 0:
                    state.max_tokens = EMPTY_RETRY_MAX_TOKENS  # the client caps it at the model's own limit
                state.messages.append({"role": "user", "content": EMPTY_NOTE})
                log.info("run.empty_reply", run_id=state.run_id, reasoning=result.usage.reasoning, retry=True)
                continue
            if not text and not has_finish:
                # The caller reports it (after trying the next model, for an ask run).
                return Outcome(OutcomeKind.ERROR, reason=EMPTY_ANSWER, error_code="empty_answer")
            if state.nudged or not has_finish:
                return Outcome(OutcomeKind.FINISHED, summary=text)
            state.nudged = True
            state.messages.append({"role": "user", "content": NUDGE})
            continue

        if state.wrapped_at is not None:
            # After the wrap-up note nothing more is read: each call gets a short refusal, and the next call is
            # asked for the answer again (at most WRAP_UP_CALLS in all).
            state.messages.extend(
                ToolResult(c.id, c.name, c.args, "denied", NOT_RUN).message() for c in result.tool_calls
            )
            continue

        results: list[ToolResult] = await deps.runtime.execute(result.tool_calls, state.steps)
        state.messages.extend(r.message() for r in results)
        state.context_tokens += sum(state.estimator.text(r.content) for r in results)

        if deps.cancel.is_set() or any(r.status == "cancelled" for r in results):
            return Outcome(OutcomeKind.CANCELLED, reason="stopped by the user")

        finish = next((r.finish for r in results if r.finish is not None), None)
        if finish is not None:
            kind = OutcomeKind.FINISHED if finish.status == "done" else OutcomeKind.BLOCKED
            return Outcome(kind, summary=finish.summary, reason=finish.reason, finish=finish)

        progressed = False
        if any(r.mutating for r in results):
            new_marker = await deps.runtime.progress_marker()
            progressed = new_marker != marker
            state.changed = state.changed or progressed
            marker = new_marker
            if (
                progressed
                and state.slim_context
                and not state.context_slimmed
                and _caches_nothing(deps.client, result.endpoint_id)
            ):
                _slim_context(state, defaults)
        tests = [r.tests for r in results if r.tests is not None]
        if tests:
            summary = json.dumps({k: tests[-1].get(k) for k in ("exit_code", "passed", "failed", "failing")})
            if summary != state.last_tests:
                progressed = True
                state.last_tests = summary
            # ADR 0051: passing tests on a worktree with no change since the last checkpoint say nothing about the
            # task (live 2026-12-22: the old tests passed, the bugs they did not cover were never fixed). A change left
            # by an earlier run or loop of the task counts; files a test run leaves behind do not.
            if green_run(tests[-1]) and await deps.runtime.has_changes():
                if (
                    state.green_marker != marker
                ):  # running the same passing tests again is still checking by hand
                    state.green_marker, state.green_step, state.done_noted = marker, state.steps, False
            else:
                state.green_marker = None
        elif state.green_marker is not None and marker != state.green_marker:
            state.green_marker, state.done_noted = None, False  # a file changed after the passing tests

        n_parse = sum(1 for r in results if r.parse_error)
        if n_parse:
            state.parse_errors.append((state.steps, n_parse))
            if _parse_error_limit(state, defaults):
                await deps.store.mark_unhealthy(result.endpoint_id, "tool-call parse errors")
                return Outcome(
                    OutcomeKind.TOOL_ERRORS, reason=f"{n_parse} tool calls with invalid JSON arguments"
                )

        # A read cut short at the output limit only showed part of what it asked for (ADR 0026): reading on from
        # there is not a re-read.
        reads = [
            (str((r.args or {}).get("path") or ""), *read_range(r.args or {}, r.content))
            for r in results
            if r.name == "read_file" and r.status == "ok"
        ]
        reason = detector.observe([(c.name, c.args or {}) for c in result.tool_calls], progressed, reads)
        if reason is not None:
            if done_steps and state.green_marker is not None:
                return _done(
                    state, f"{reason}, but {DONE_REASON}"
                )  # check the work instead of a loop stop (E4)
            return Outcome(OutcomeKind.LOOP, reason=reason)
        if done_steps and state.green_marker is not None:
            idle = state.steps - state.green_step
            if idle >= 2 * done_steps:
                return _done(state, f"{DONE_REASON} for {idle} steps")
            if idle >= done_steps and not state.done_noted:
                state.done_noted = True
                state.messages.append({"role": "user", "content": DONE_NOTE.format(step=state.green_step)})
        elif write_steps and state.steps >= write_steps and not (state.changed or state.write_noted):
            state.write_noted = True
            state.messages.append({"role": "user", "content": WRITE_NOTE.format(steps=state.steps)})
            log.info("run.write_note", run_id=state.run_id, steps=state.steps)
