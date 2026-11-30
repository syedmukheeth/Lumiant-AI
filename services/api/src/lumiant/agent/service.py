"""AgentService: one bounded, audited pass from a question to a grounded answer.

`chat_events` yields progress events (understand → each tool → grounding → answer) so the browser can show the
agent's work as it happens; `chat` runs the same pass and returns only the final answer.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Iterator
from typing import Any

from pydantic import ValidationError

from lumiant.agent import smalltalk
from lumiant.agent.budget import EXHAUSTED_NOTICE, AiBudget
from lumiant.agent.context import MAX_HISTORY, ChatContext, HistoryTurn
from lumiant.agent.grounding import evidence_from, ungrounded_numbers
from lumiant.agent.providers import (
    MAX_ROUNDS,
    SUGGESTIONS,
    Decision,
    Provider,
    RuleBasedProvider,
    ToolCall,
    build_provider,
)
from lumiant.agent.tools import TOOLS, ToolContext, ToolOutput, visible_warehouses
from lumiant.auth.principal import Principal
from lumiant.core.config import Settings
from lumiant.core.errors import AppError
from lumiant.core.logging import request_id_var
from lumiant.core.ratelimit import Limiter
from lumiant.query.plan import QueryPlan
from lumiant.query.service import QueryService, meta_warnings

log = logging.getLogger("lumiant.agent")
MAX_TOOL_CALLS = 4  # per round
MAX_TOTAL_CALLS = 10  # per question, across rounds
MAX_QUESTION_CHARS = 500
WITHHELD_ANSWER = (
    "I couldn't verify the figures in that answer against your data, so I have not shown it. "
    "Try one of the questions below, or ask for a specific analysis."
)
Event = dict[str, Any]

TOOL_LABELS = {
    "inventory_summary": "Totalling inventory",
    "stock_position": "Looking up where the item is held",
    "stock_by": "Grouping stock",
    "top_value_items": "Ranking items by value",
    "below_reorder": "Checking reorder levels",
    "excess_stock": "Checking maximum stock levels",
    "dormant": "Scanning movement history",
    "expiring_lots": "Checking lot expiry dates",
    "data_quality": "Running data-quality checks",
    "cost_comparison": "Comparing costing methods",
    "special_storage": "Reading storage requirements",
    "concentration": "Computing value concentration",
    "insights": "Running every insight check",
    "query_inventory": "Querying the inventory data",
    "search_knowledge": "Looking up definitions",
    "inventory_levers": "Sizing where money is tied up",
    "calculate": "Calculating",
    "stock_ageing": "Ageing the stock",
    "value_trend": "Rebuilding the value trend",
    "computed_abc": "Classifying items by value",
    "open_purchase_orders": "Reading open purchase orders",
    "order_fulfilment": "Checking order fulfilment",
    "material_plan": "Planning material requirements",
    "bom_explosion": "Exploding the bill of materials",
    "supplier_comparison": "Comparing suppliers",
    "customer_commitment": "Checking customer commitments",
    "duplicate_items": "Looking for duplicate items",
    "lifecycle_review": "Reviewing item lifecycles",
    "planning_scope": "Checking what planning data exists",
}
# A page filter narrows a tool unless the tool groups by that same field (then the comparison is the point).
_FILTER_DIMENSION = {
    "warehouse_id": "warehouse",
    "item_group": "item_group",
    "stage": "stage",
    "stock_status": "stock_status",
    "abc_class": "abc",
}
_FILTER_LABEL = {
    "warehouse_id": "warehouse",
    "item_group": "item group",
    "stage": "stage",
    "stock_status": "stock status",
    "abc_class": "ABC class",
}


def _label(call: ToolCall) -> str:
    label = TOOL_LABELS.get(call.name, call.name)
    if call.name == "stock_by" and call.args.get("dimension"):
        label += " by " + str(call.args["dimension"]).replace("_", " ")
    return label


def _unique(warnings: list[dict[str, str]]) -> list[dict[str, str]]:
    """Each warning once, in first-seen order (several tools can report the same one)."""
    seen: set[tuple[str, str]] = set()
    out: list[dict[str, str]] = []
    for w in warnings:
        key = (w.get("code", ""), w.get("message", ""))
        if key not in seen:
            seen.add(key)
            out.append(w)
    return out


def _step(step_id: str, label: str, status: str, **extra: Any) -> Event:
    return {"type": "step", "id": step_id, "label": label, "status": status, **extra}


class AgentService:
    def __init__(self, query: QueryService, settings: Settings, limiter: Limiter | None = None) -> None:
        self.query = query
        self.settings = settings
        self.budget = AiBudget(limiter, settings.ai_daily_calls)

    def _provider(self, principal: Principal) -> tuple[Provider, str | None]:
        tenant = self.query.tenants.get(principal.tenant_id)
        s = self.settings
        secret, model = (
            (s.gemini_api_key, s.gemini_model) if s.agent_provider == "gemini" else (s.anthropic_api_key, s.agent_model)
        )
        return build_provider(
            configured=s.agent_provider,
            api_key=secret.get_secret_value() if secret else None,
            model=model,
            tenant_approved=tenant.ai.external_provider_approved,
            max_output_tokens=s.gemini_max_output_tokens,
            temperature=s.gemini_temperature,
        )

    def _spend(self, principal: Principal, what: str) -> bool:
        """One external model call from the organisation's daily allowance; a refusal is audited once per call."""
        if self.budget.spend(principal.tenant_id):
            return True
        self.query.record(principal, "agent:budget", None, "deny", "denied", reason=f"ai_daily_calls:{what}")
        return False

    def _run_tool(self, ctx: ToolContext, call: ToolCall) -> ToolOutput:
        tool = TOOLS.get(call.name)
        if tool is None or not all(ctx.principal.has(p) for p in tool.permissions):
            # Same message for "unknown" and "not allowed": the model/user learns nothing about hidden tools.
            return ToolOutput(call.name, call.name, "That analysis is not available to your role.", ok=False)
        try:
            args = tool.args.model_validate(call.args)
        except ValidationError:
            return ToolOutput(
                call.name, call.name, "I could not use those arguments safely, so I did not run the analysis.", ok=False
            )
        try:
            return tool.run(ctx, args)
        except AppError as exc:
            return ToolOutput(
                call.name, call.name, exc.message, warnings=[{"code": exc.code, "message": exc.message}], ok=False
            )

    # ------------------------------------------------------------------------------------ screen context
    def _check_context(self, ctx: ToolContext) -> Decision | None:
        """Selected/filtered warehouses must be visible to the principal and selected items must exist."""
        c = ctx.context
        if c is None:
            return None
        warehouses = [s.id for s in c.selections if s.kind == "warehouse"]
        if c.filters.warehouse_id:
            warehouses.append(c.filters.warehouse_id)
        if warehouses:
            visible = {str(w["warehouse_id"]) for w in visible_warehouses(ctx)}
            if any(w not in visible for w in warehouses):
                self.query.record(
                    ctx.principal, "agent:context", "warehouse", "deny", "denied", reason="forbidden_scope"
                )
                return Decision(
                    "unsupported",
                    message="That selection is outside the warehouses you can see, so I did not analyse it.",
                )
        for item_id in [s.id for s in c.selections if s.kind == "item"]:
            plan = QueryPlan.model_validate(
                {
                    "dataset": "item",
                    "dimensions": ["item_id"],
                    "filters": [{"field": "item_id", "op": "eq", "value": item_id}],
                }
            )
            if not self.query.run_plan(plan, ctx.principal, action="agent:resolve_item").rows:
                return Decision("unsupported", message="I couldn't find the selected item in the item master.")
        return None

    @staticmethod
    def _narrow(calls: list[ToolCall], ctx: ToolContext) -> list[ToolCall]:
        """Apply the user's filters (Analyst filter bar or page filters) to every tool that accepts them."""
        f = ctx.context.filters if ctx.context else None
        if f is None:
            return calls
        out = []
        for call in calls:
            tool = TOOLS.get(call.name)
            if tool is not None:
                fields = tool.args.model_fields
                args = dict(call.args)
                for key, dimension in _FILTER_DIMENSION.items():
                    value = getattr(f, key)
                    if value and key in fields and args.get(key) is None and args.get("dimension") != dimension:
                        args[key] = value
                call = ToolCall(call.name, args)
            out.append(call)
        return out

    @staticmethod
    def _unapplied_filters(calls: list[ToolCall], ctx: ToolContext) -> list[dict[str, str]]:
        """Filters the user set that none of the answering tools could apply: said plainly, never silently dropped."""
        f = ctx.context.filters if ctx.context else None
        if f is None or not calls:
            return []
        out = []
        for key, dimension in _FILTER_DIMENSION.items():
            value = getattr(f, key)
            if not value:
                continue
            applied = any(
                (tool := TOOLS.get(c.name)) is not None
                and (key in tool.args.model_fields or c.args.get("dimension") == dimension)
                for c in calls
            )
            if not applied:
                label = _FILTER_LABEL[key]
                out.append(
                    {
                        "code": "filter_not_applied",
                        "message": f"The {label} filter ({value}) does not apply to this analysis, so it covers every "
                        f"{label} you can see.",
                    }
                )
        return out

    # ------------------------------------------------------------------------------------ the pass
    def chat(
        self,
        principal: Principal,
        message: str,
        context: ChatContext | None = None,
        history: list[HistoryTurn] | None = None,
    ) -> dict[str, Any]:
        final: dict[str, Any] | None = None
        for event in self.chat_events(principal, message, context, history):
            if event["type"] == "answer":
                final = event["answer"]
        assert final is not None
        return final

    def chat_events(
        self,
        principal: Principal,
        message: str,
        context: ChatContext | None = None,
        history: list[HistoryTurn] | None = None,
    ) -> Iterator[Event]:
        started = time.perf_counter()
        question = " ".join(message.split())[:MAX_QUESTION_CHARS]
        ctx = ToolContext(self.query, principal, context, list(history or [])[-MAX_HISTORY:], question=question)
        steps: list[Event] = []

        def done(event: Event) -> Event:
            steps.append(event)
            return event

        deadline = started + self.settings.ai_request_deadline_s
        yield _step("understand", "Understanding the question", "running")
        provider, notice = self._provider(principal)
        decision: Decision
        refusal = self._check_context(ctx)
        small_talk = smalltalk.reply(question, principal.display_name)
        if refusal is not None:
            provider, notice, decision = RuleBasedProvider(), None, refusal
        elif small_talk is not None:
            # "hey", "thanks", "who are you?": answered directly; no data is read and nothing goes to a model.
            provider, decision = RuleBasedProvider(), Decision("reply", message=small_talk)
        elif provider.external and not self._spend(principal, "decide"):
            provider, notice = RuleBasedProvider(), EXHAUSTED_NOTICE
            decision = provider.decide(question, ctx)
        else:
            try:
                decision = provider.decide(question, ctx)
            except Exception as exc:
                if not provider.external:
                    raise
                log.warning("external_provider_failed", extra={"error_type": type(exc).__name__})
                provider, notice = (
                    RuleBasedProvider(),
                    "The external AI provider is unavailable; using built-in question matching.",
                )
                decision = provider.decide(question, ctx)
        calls = self._narrow(decision.calls[:MAX_TOOL_CALLS], ctx) if decision.kind == "tools" else []
        plan_detail = (
            ", ".join(_label(c).lower() for c in calls)
            if calls
            else ("conversation" if decision.kind == "reply" else decision.kind)
        )
        yield done(_step("understand", "Understanding the question", "done", detail=plan_detail, mode=provider.name))

        embed = getattr(provider, "embed", None) if provider.external else None
        if embed is not None:

            def budgeted_embed(texts: list[str], task: str) -> list[list[float]]:
                # A spent allowance makes knowledge search fall back to keywords (it already does on any embed error).
                if not self._spend(principal, "embed"):
                    raise RuntimeError("AI allowance used up")
                return embed(texts, task)  # type: ignore[no-any-return]

            ctx.embedder, ctx.embed_key = budgeted_embed, getattr(provider, "embed_key", provider.name)

        # Tool rounds. Rule-based providers decide once; a multi-step provider (`advance`) sees each round's results
        # and may ask for more, within MAX_ROUNDS rounds and MAX_TOTAL_CALLS calls; its last text is the answer.
        advance = getattr(provider, "advance", None) if provider.external else None
        outputs: list[ToolOutput] = []
        all_calls: list[ToolCall] = []
        prose: str | None = None
        last_round_ok = True
        stepped = False  # whether the model was consulted after tools ran (compose or advance)
        rounds = 0
        while calls:
            round_outputs: list[ToolOutput] = []
            for call in calls:
                step_id, label = f"tool:{len(all_calls)}", _label(call)
                all_calls.append(call)
                yield _step(step_id, label, "running", tool=call.name)
                t0 = time.perf_counter()
                out = self._run_tool(ctx, call)
                out.index = len(ctx.prior)
                ctx.prior.append(out)  # `calculate` refers to earlier results of this question by position
                round_outputs.append(out)
                rows = sum(len(b.get("rows", [])) for b in out.blocks)
                ms = round((time.perf_counter() - t0) * 1000)
                yield done(_step(step_id, label, "done" if out.ok else "failed", tool=call.name, rows=rows, ms=ms))
                for block in out.blocks:
                    yield {"type": "block", "step": step_id, "block": block}
            outputs += round_outputs
            last_round_ok = all(o.ok for o in round_outputs)
            rounds += 1
            if advance is None:
                break
            final = rounds >= MAX_ROUNDS or len(all_calls) >= MAX_TOTAL_CALLS
            step_id = f"think:{rounds}"
            yield _step(step_id, "Reviewing the results", "running")
            # Past the time limit, or with the allowance spent, the answer is written from the results so far.
            if time.perf_counter() > deadline:
                yield done(_step(step_id, "Reviewing the results", "failed", detail="time limit reached"))
                notice = notice or "The AI took too long, so this answer is written from the results so far."
                break
            if not self._spend(principal, "advance"):
                yield done(_step(step_id, "Reviewing the results", "failed", detail="AI allowance used up"))
                notice = notice or EXHAUSTED_NOTICE
                break
            stepped = True
            try:
                nxt = advance(round_outputs, ctx, final=final)
            except Exception as exc:
                log.warning("external_advance_failed", extra={"error_type": type(exc).__name__})
                yield done(_step(step_id, "Reviewing the results", "failed"))
                break
            if nxt.kind == "tools" and nxt.calls and not final:
                calls = self._narrow(nxt.calls[: min(MAX_TOOL_CALLS, MAX_TOTAL_CALLS - len(all_calls))], ctx)
                detail = ", ".join(_label(c).lower() for c in calls)
                yield done(_step(step_id, "Reviewing the results", "done", detail=f"next: {detail}"))
                continue
            prose = nxt.message.strip() or None
            yield done(_step(step_id, "Reviewing the results", "done", detail="ready to answer"))
            break
        calls = all_calls

        evidence = evidence_from(question, outputs)
        template = "\n\n".join(o.answer for o in outputs) if outputs else decision.message
        answer, grounding = template, {"passed": True, "ungrounded": [], "source": "template"}
        if (
            outputs
            and provider.external
            and advance is None
            and all(o.ok for o in outputs)
            and time.perf_counter() <= deadline
            and self._spend(principal, "compose")
        ):
            yield _step("compose", "Writing the answer", "running")
            stepped = True
            try:
                prose = provider.compose(question, outputs, ctx)
            except Exception as exc:
                log.warning("external_compose_failed", extra={"error_type": type(exc).__name__})
                prose = None
            yield done(_step("compose", "Writing the answer", "done"))
        if stepped and prose and outputs and any(o.ok for o in outputs) and last_round_ok:
            bad = ungrounded_numbers(prose, evidence)
            if bad:
                grounding = {
                    "passed": True,
                    "ungrounded": bad,
                    "source": "template",
                    "note": "AI wording rejected: it contained numbers not in the results.",
                }
            else:
                answer, grounding = prose, {"passed": True, "ungrounded": [], "source": "model"}
        blocked = False
        if outputs:
            bad_template = ungrounded_numbers(answer, evidence)
            if bad_template:
                # Should be impossible (templates only hold result values), but a sentence that fails the check is
                # never shown: the result tables stay, because they are the query output itself.
                log.error("template_ungrounded", extra={"count": len(bad_template)})
                blocked, answer = True, WITHHELD_ANSWER
                grounding = {
                    "passed": False,
                    "ungrounded": bad_template,
                    "source": "blocked",
                    "note": "Answer withheld: it contained numbers not found in the results.",
                }
            verdict = "every number traced to the results" if grounding["passed"] else "answer withheld"
            status = "done" if grounding["passed"] else "failed"
            yield done(_step("ground", "Checking every number against the results", status, detail=verdict))
        elif provider.external:
            # No tool ran, so nothing supports a figure, not even one the user typed: a model must not confirm it.
            bad_model = ungrounded_numbers(answer, set())
            if bad_model:
                log.warning("model_answer_withheld", extra={"count": len(bad_model)})
                blocked, answer = True, WITHHELD_ANSWER
                grounding = {
                    "passed": False,
                    "ungrounded": bad_model,
                    "source": "blocked",
                    "note": "AI answer withheld: it contained numbers but no analysis ran.",
                }
                yield done(_step("ground", "Checking every number against the results", "failed", detail="withheld"))

        sent_rows = getattr(provider, "sent_rows", 0)
        self.query.record(
            principal,
            "agent:chat",
            None,
            "allow",
            "ok",
            fields=tuple(c.name for c in calls),
            rows=sum(len(b.get("rows", [])) for o in outputs for b in o.blocks),
            reason=f"{provider.name}:{decision.kind}"
            + (":context" if context and context.selections else "")
            + (":blocked" if blocked else ""),
        )
        if provider.external:
            self.query.record(
                principal,
                "agent:disclosure",
                None,
                "allow",
                "ok",
                fields=("question", "tool_results"),
                rows=sent_rows,
                reason=provider.name,
            )

        follow = list(dict.fromkeys(f for o in outputs for f in o.follow_ups))
        if decision.kind == "unsupported" and not outputs:
            follow = SUGGESTIONS[:5]
        elif decision.kind == "reply":
            follow = SUGGESTIONS[:4]
        warnings = _unique([w for o in outputs for w in o.warnings])
        if outputs:
            warnings += self._unapplied_filters(calls, ctx)
        if outputs:  # any figure shown carries the data's freshness (ISSUES #47), once per answer
            seen = {w["code"] for w in warnings}
            for w in meta_warnings(self.query.tenant_meta(principal.tenant_id)):
                if w.code not in seen:
                    warnings.append({"code": w.code, "message": w.message})
        yield {
            "type": "answer",
            "answer": {
                "mode": provider.name,
                "notice": notice,
                "kind": decision.kind,
                "answer": answer,
                "blocks": [b for o in outputs for b in o.blocks],
                "tool_calls": [{"name": c.name, "args": c.args} for c in calls],
                "provenance": [o.provenance for o in outputs if o.provenance],
                "warnings": warnings,
                "follow_ups": follow,
                "choices": decision.choices,
                "grounding": grounding,
                "steps": steps,
                "elapsed_ms": round((time.perf_counter() - started) * 1000),
                "request_id": request_id_var.get(),
            },
        }

    def record_feedback(self, principal: Principal, rating: str, reason: str | None) -> None:
        self.query.record(principal, "agent:feedback", None, "allow", "ok", reason=f"{rating}:{(reason or '')[:40]}")
