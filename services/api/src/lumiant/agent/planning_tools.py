"""Planning tools for the assistant: fulfilment, material plan, BOM, suppliers, commitments, duplicates, lifecycle.

Each tool calls `PlanningService` (the same code the API uses) and words its answer only from the returned data, so
the grounding check can trace every number. Answers are recommendations; nothing is ordered, approved or changed.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from typing import Any

from pydantic import Field

from lumiant.agent.tools import Block, NoArgs, ToolContext, ToolDef, ToolOutput, _Args, _col
from lumiant.auth.permissions import Permission
from lumiant.planning.service import POLICIES, PlanningService

Code = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.\-/ ]+$")


class OrderArgs(_Args):
    order_id: str | None = Field(
        default=None, min_length=1, max_length=64, description="Customer order id; omit for all open orders"
    )


class CommitmentArgs(_Args):
    order_id: str | None = Field(
        default=None, min_length=1, max_length=64, description="Customer order or order line (SO-1001 or SO-1001/10)"
    )
    hint: str | None = Field(
        default=None, max_length=300, description="The user's words, to pick the order by customer or product named"
    )


def _pick_by_hint(rows: list[dict[str, Any]], hint: str | None) -> list[dict[str, Any]]:
    """At-risk lines whose customer, item or item word (FG-PUMP-100 -> "pump") the user named."""
    if not hint:
        return []
    text = hint.upper()
    words = set(re.findall(r"[A-Z0-9]+", text))
    picked = []
    for r in rows:
        cust, item = str(r["customer_id"]).upper(), str(r["item_id"]).upper()
        parts = {w for w in re.split(r"[-_./ ]", item) if len(w) >= 4 and w.isalpha()}
        cust_parts = {w for w in re.split(r"[-_./ ]", cust) if len(w) >= 4 and w.isalpha() and w != "CUST"}
        if cust in text or item in text or parts & words or cust_parts & words:
            picked.append(r)
    return picked


class ItemFilterArgs(_Args):
    item_id: str | None = Field(default=None, min_length=1, max_length=64, description="Only this item; omit for all")


class BomArgs(_Args):
    item_id: str = Field(min_length=1, max_length=64, description="Item to explode")
    quantity: Decimal = Field(default=Decimal(1), gt=0, le=Decimal("1e9"))


class SupplierArgs(_Args):
    item_id: str = Field(min_length=1, max_length=64, description="Item to source")
    quantity: Decimal = Field(gt=0, le=Decimal("1e9"), description="Quantity needed")
    need_date: date | None = Field(default=None, description="Date the material is needed")
    policy: str = Field(default="balanced", pattern="^(" + "|".join(POLICIES) + ")$", description="Ranking policy")


class ScopeArgs(_Args):
    question: str = Field(min_length=1, max_length=1000)


def _svc(ctx: ToolContext) -> PlanningService:
    return PlanningService(ctx.query)


def _table(title: str, cols: list[tuple[str, str, str]], rows: list[dict[str, Any]]) -> Block:
    return {"type": "table", "title": title, "columns": [_col(k, label, kind) for k, label, kind in cols], "rows": rows}


def _blockers(issues: list[dict[str, Any]]) -> list[str]:
    return [i["message"] for i in issues if i.get("severity") in ("blocker", "warning")][:3]


def order_fulfilment(ctx: ToolContext, a: OrderArgs) -> ToolOutput:
    out = _svc(ctx).fulfilment(ctx.principal, order_id=a.order_id)
    lines = out["lines"]
    late = [ln for ln in lines if not ln["on_time"]]
    if not late:
        answer = f"All {len(lines)} open order line{'s' if len(lines) != 1 else ''} can be delivered on time."
    else:
        worst = sorted(late, key=lambda ln: (ln["ready"] is not None, -(ln["late_days"] or 0)))[0]
        when = (
            f"is ready {worst['ready']}, {worst['late_days']} working days after its due date {worst['due']}"
            if worst["ready"]
            else f"cannot be dated (due {worst['due']})"
        )
        answer = (
            f"{len(lines) - len(late)} of {len(lines)} open order lines can be delivered on time. "
            f"{worst['key']} ({worst['quantity']} {worst['item_id']}) {when}"
            + (f": {worst['reasons'][0]}" if worst["reasons"] else ".")
        )
    cols = [
        ("key", "Order line", "text"),
        ("item_id", "Item", "text"),
        ("quantity", "Qty", "qty"),
        ("due", "Due", "date"),
        ("from_stock", "From stock", "qty"),
        ("from_receipts", "Open POs", "qty"),
        ("from_alternates", "Alternates", "qty"),
        ("from_planned", "To make / buy", "qty"),
        ("ready", "Ready", "date"),
        ("on_time", "On time", "text"),
    ]
    rows = [{**ln, "on_time": "yes" if ln["on_time"] else "no", "uom": ""} for ln in lines]
    out = {**out, "summary": {"lines": len(lines), "on_time": len(lines) - len(late), "late": len(late)}}
    return ToolOutput(
        "order_fulfilment",
        "Order fulfilment",
        answer,
        [_table("Open order lines", cols, rows)],
        None,
        [{"code": "recommendation_only", "message": "Planning result; nothing is booked or changed."}],
        ["Which materials should we buy?", "Show the material plan"],
        out,
    )


def material_plan(ctx: ToolContext, a: ItemFilterArgs) -> ToolOutput:
    out = _svc(ctx).material_plan(ctx.principal, item_id=a.item_id)
    rows = out["planned_orders"]
    buy = [r for r in rows if r["action"] == "buy"]
    make = [r for r in rows if r["action"] == "make"]
    overdue = [r for r in rows if r["release"] and r["release"] < out["today"]]
    undated = [r for r in rows if r["release"] is None]
    answer = f"{len(rows)} planned orders: {len(buy)} to buy and {len(make)} to make."
    if overdue:
        first = overdue[0]
        answer += f" {len(overdue)} should already have been released, e.g. {first['action']} {first['quantity']} {first['item_id']} by {first['release']}."
    if undated:
        answer += f" {len(undated)} cannot be dated because a lead time or BOM is missing."
    cols = [
        ("item_id", "Item", "text"),
        ("warehouse_id", "Warehouse", "text"),
        ("action", "Make / buy", "text"),
        ("quantity", "Quantity", "qty"),
        ("release", "Release by", "date"),
        ("need", "Needed", "date"),
        ("ready", "Earliest ready", "date"),
        ("explanation", "Why", "text"),
    ]
    out = {
        **out,
        "summary": {
            "orders": len(rows),
            "buy": len(buy),
            "make": len(make),
            "overdue": len(overdue),
            "undated": len(undated),
        },
    }
    return ToolOutput(
        "material_plan",
        "Material plan",
        answer,
        [_table("Planned orders", cols, [{**r, "uom": ""} for r in rows])],
        None,
        [
            {
                "code": "recommendation_only",
                "message": "Planned orders are suggestions; no purchase or production order is created.",
            }
        ],
        ["Compare suppliers for the first item to buy"],
        out,
    )


def bom_explosion(ctx: ToolContext, a: BomArgs) -> ToolOutput:
    out = _svc(ctx).bom(ctx.principal, a.item_id, a.quantity)
    totals = out["totals"]
    blockers = _blockers(out["issues"])
    answer = (
        f"Making {out['quantity']} {a.item_id} needs {len(totals)} components: "
        + ", ".join(f"{v} {k}" for k, v in list(totals.items())[:6])
        + ("." if len(totals) <= 6 else ", …")
    )
    if blockers:
        answer += " " + blockers[0]
    rows = [{"component_id": k, "quantity": v, "uom": ""} for k, v in totals.items()]
    out = {**out, "summary": {"components": len(totals)}}
    return ToolOutput(
        "bom_explosion",
        "BOM explosion",
        answer,
        [
            _table(
                f"Components for {out['quantity']} {a.item_id}",
                [("component_id", "Component", "text"), ("quantity", "Quantity", "qty")],
                rows,
            )
        ],
        None,
        [],
        [],
        out,
    )


def supplier_comparison(ctx: ToolContext, a: SupplierArgs) -> ToolOutput:
    out = _svc(ctx).suppliers(ctx.principal, a.item_id, a.quantity, need_date=a.need_date, policy=a.policy)
    answer = out["recommendation"]
    if out["gaps"]:
        answer += " " + out["gaps"][0]
    excluded = [o for o in out["offers"] if not o["eligible"]]
    if excluded:
        answer += " Not eligible: " + "; ".join(f"{o['supplier_name']} ({o['reasons'][0]})" for o in excluded[:3]) + "."
    cols = [
        ("rank", "Rank", "int"),
        ("supplier_name", "Supplier", "text"),
        ("effective_unit_cost", "Cost per unit needed", "text"),
        ("currency", "Currency", "text"),
        ("earliest_delivery", "Earliest delivery", "date"),
        ("rejection_pct", "Rejected %", "text"),
        ("on_time_pct", "On time %", "text"),
        ("score", "Score", "text"),
        ("eligible", "Eligible", "text"),
    ]
    rows = [{**o, "eligible": "yes" if o["eligible"] else "no: " + "; ".join(o["reasons"])} for o in out["offers"]]
    return ToolOutput(
        "supplier_comparison",
        "Supplier comparison",
        answer,
        [_table(f"Offers for {a.item_id} ({a.policy})", cols, rows)],
        None,
        [{"code": "recommendation_only", "message": "No purchase order is created or approved."}],
        [],
        out,
    )


def duplicate_items(ctx: ToolContext, a: NoArgs) -> ToolOutput:
    out = _svc(ctx).duplicates(ctx.principal)
    found = out["findings"]
    if not found:
        answer = "No probable or possible duplicate item records were found."
    else:
        f = found[0]
        answer = f"{len(found)} item pairs need review. {f['item_a']} and {f['item_b']}: {f['verdict'].replace('_', ' ')} ({'; '.join(f['reasons'])})."
    cols = [
        ("item_a", "Item", "text"),
        ("item_b", "Item", "text"),
        ("verdict", "Verdict", "text"),
        ("confidence", "Confidence", "text"),
        ("action", "Action", "text"),
    ]
    rows = [{**f, "reasons": "; ".join(f["reasons"])} for f in found]
    out = {**out, "summary": {"pairs": len(found)}}
    return ToolOutput(
        "duplicate_items",
        "Duplicate items",
        answer,
        [_table("Possible duplicates", cols, rows)],
        None,
        [{"code": "review_only", "message": "Nothing is merged, renamed or deleted."}],
        [],
        out,
    )


def lifecycle_review(ctx: ToolContext, a: NoArgs) -> ToolOutput:
    out = _svc(ctx).lifecycle(ctx.principal)
    found = out["findings"]
    by: dict[str, list[dict[str, Any]]] = {}
    for f in found:
        by.setdefault(f["verdict"], []).append(f)
    parts = [f"{len(v)} {k.replace('_', ' ')}" for k, v in sorted(by.items())]
    answer = ("Lifecycle review: " + ", ".join(parts) + ".") if parts else "No lifecycle findings for items with stock."
    if by.get("critical_keep"):
        answer += f" {by['critical_keep'][0]['item_id']} is kept although it has not moved: it is marked critical."
    cols = [
        ("item_id", "Item", "text"),
        ("verdict", "Verdict", "text"),
        ("on_hand", "On hand", "qty"),
        ("action", "Action", "text"),
        ("evidence", "Evidence", "text"),
    ]
    rows = [{**f, "evidence": "; ".join(f["evidence"]), "uom": ""} for f in found]
    out = {**out, "summary": {k: len(v) for k, v in by.items()}}
    return ToolOutput(
        "lifecycle_review",
        "Lifecycle review",
        answer,
        [_table("Lifecycle findings", cols, rows)],
        None,
        [{"code": "review_only", "message": "An authorised user decides; nothing is disposed of."}],
        [],
        out,
    )


def planning_scope(ctx: ToolContext, a: ScopeArgs) -> ToolOutput:
    out = _svc(ctx).assess(ctx.principal, a.question)
    if out["capability_gaps"]:
        answer = "This cannot be calculated yet: " + " ".join(out["capability_gaps"])
    elif out["missing"]:
        answer = "Some of this can be answered, but data is missing: " + " ".join(out["questions"][:3])
    else:
        answer = "The data needed for this is available; ask about orders, materials, suppliers or BOMs directly."
    return ToolOutput("planning_scope", "What can be calculated", answer, [], None, [], out["questions"][:3], out)


def customer_commitment(ctx: ToolContext, a: CommitmentArgs) -> ToolOutput:
    svc = _svc(ctx)
    listing = svc.commitments(ctx.principal)
    at_risk = listing["at_risk"]
    by_value = sorted(at_risk, key=lambda r: Decimal(r["order_value"] or 0), reverse=True)  # most value at stake first
    key = None
    basis = ""
    note = ""
    if a.order_id:
        wanted = a.order_id.upper()
        key = next(
            (r["key"] for r in at_risk if r["key"].upper() == wanted or r["key"].upper().startswith(wanted + "/")), None
        )
        if key is None:
            known = svc.fulfilment(ctx.principal, order_id=wanted.split("/")[0])["lines"]
            known = [ln for ln in known if "/" not in wanted or ln["key"].upper() == wanted]
            note = (
                f"{a.order_id} is on time with the current plan; no premium sourcing is needed."
                if known
                else f"I couldn't find an open order {a.order_id} in your scope."
            )
    elif by_value:
        named = _pick_by_hint(by_value, a.hint)
        key = (named or by_value)[0]["key"]
        basis = "" if named else "the highest-value order at risk, "
    if key is None:
        answer = note or "Every open order line can be delivered on time; no premium sourcing is needed."
        out = {**listing, "summary": {"at_risk": len(at_risk)}}
        return ToolOutput(
            "customer_commitment",
            "Customer commitment protection",
            answer,
            [],
            None,
            [{"code": "recommendation_only", "message": "Nothing is ordered or approved."}],
            [],
            out,
        )
    out = svc.commitment(ctx.principal, key)
    opts = out["options"]
    rec = next((o for o in opts if o["recommended"]), None)
    exp = out["exposure"]
    if not out["at_risk"]:
        answer = f"{key} is on time with the current plan; no premium sourcing is needed."
    elif out["feasible"] and rec:
        answer = (
            f"{key} ({basis}{out['quantity']} {out['item_id']} for {out['customer_id']}, due {out['due']}) can still be "
            f"delivered on {out['recommended_delivery']} by sourcing from {rec['label']}."
        )
        if exp.get("order_value") is not None:
            answer += f" Order value at stake: {exp['order_value']} {exp['currency']}."
        if out["explanation"]:
            answer += " " + out["explanation"][0]
    else:
        answer = f"No eligible sourcing option delivers {key} ({basis}{out['item_id']} for {out['customer_id']}) by {out['due']}."
        if out["fallbacks"]:
            answer += " " + " ".join(out["fallbacks"][:2])
    cols = [
        ("label", "Option", "text"),
        ("material_id", "Material", "text"),
        ("material_arrival", "Material arrival", "date"),
        ("production_complete", "Production completion", "date"),
        ("customer_delivery", "Customer delivery", "date"),
        ("total_cost", "Total cost", "text"),
        ("incremental_cost", "vs cheapest eligible", "text"),
        ("feasible", "Feasible", "text"),
    ]
    rows = [
        {
            **o,
            "feasible": ("yes" if o["meets_deadline"] else "no")
            if o["eligible"]
            else "not eligible: " + "; ".join(o["reasons"]),
        }
        for o in opts
    ]
    others = [r["key"] for r in by_value if r["key"] != key]
    if others and not a.order_id:
        answer += f" {len(at_risk)} order lines are at risk in total; ask about any of them, e.g. {others[0]}."
    out = {
        **out,
        "at_risk_lines": at_risk,
        "summary": {
            "at_risk": len(at_risk),
            "options": len(opts),
            "eligible": sum(1 for o in opts if o["eligible"]),
            "meet_deadline": sum(1 for o in opts if o["eligible"] and o["meets_deadline"]),
        },
    }
    return ToolOutput(
        "customer_commitment",
        "Customer commitment protection",
        answer,
        [_table(f"Sourcing options for {key} (due {out['due']})", cols, rows)],
        None,
        [
            {
                "code": "approval_required",
                "message": "Recommendation only: a buyer approves; no purchase order is created.",
            }
        ],
        ["Compare suppliers for the critical material", "Which orders are at risk?"],
        out,
    )


def purchase_plan(ctx: ToolContext, a: NoArgs) -> ToolOutput:
    out = _svc(ctx).purchase_plan(ctx.principal)
    s = out["summary"]
    lines = out["lines"]
    totals = ", ".join(f"{v} {k}" for k, v in s["totals"].items())
    answer = (
        f"{s['lines']} purchase lines are needed for open orders"
        + (f", about {totals} with the recommended suppliers" if totals else "")
        + "."
    )
    if s["overdue"]:
        first = next(ln for ln in lines if ln["release_overdue"])
        answer += (
            f" {s['overdue']} should already have been ordered, e.g. {first['quantity']} {first['item_id']}"
            + (f" from {first['supplier_name']}" if first["supplier_name"] else "")
            + f" (order by {first['release']})."
        )
    if s["without_supplier"]:
        answer += f" {s['without_supplier']} have no eligible supplier yet."
    cols = [
        ("item_id", "Item", "text"),
        ("warehouse_id", "Warehouse", "text"),
        ("quantity", "Quantity", "qty"),
        ("release", "Order by", "date"),
        ("need", "Needed", "date"),
        ("supplier_name", "Supplier", "text"),
        ("total_cost", "Cost", "money"),
        ("earliest_delivery", "Delivery", "date"),
    ]
    rows = [{**ln, "uom": "", "supplier_name": ln["supplier_name"] or "no eligible supplier"} for ln in lines]
    return ToolOutput(
        "purchase_plan",
        "Purchase plan",
        answer,
        [_table("What to buy, from whom", cols, rows)],
        None,
        [{"code": "recommendation_only", "message": "No purchase order is created or approved."}],
        ["Compare suppliers for the first item", "Can we move stock instead of buying?"],
        out,
    )


def lead_time_review(ctx: ToolContext, a: ItemFilterArgs) -> ToolOutput:
    out = _svc(ctx).lead_times(ctx.principal)
    rows = [r for r in out["rows"] if a.item_id is None or r["item_id"] == a.item_id]
    if a.item_id and rows:
        r = rows[0]
        when = f"{r['lead_days']} working days" if r["lead_days"] is not None else "not maintained"
        answer = f"{r['item_id']} ({r['procurement']}): planning lead time {when}"
        if r["total_days"] is not None:
            answer += f", {r['total_days']} days including receiving and inspection"
        if r["fastest_supplier"]:
            answer += f"; fastest approved quote {r['fastest_days']} days from {r['fastest_supplier']}"
        answer += "." + (f" {r['note']}" if r["note"] else "")
    else:
        s = out["summary"]
        answer = f"Lead times reviewed for {s['items']} items: {s['missing']} missing and {s['check']} to check."
        first = next((r for r in rows if r["status"] == "missing"), None)
        if first:
            answer += f" {first['item_id']}: {first['note']}"
    cols = [
        ("item_id", "Item", "text"),
        ("warehouse_id", "Warehouse", "text"),
        ("procurement", "Make / buy", "text"),
        ("lead_days", "Lead time (days)", "int"),
        ("total_days", "Total (days)", "int"),
        ("fastest_supplier", "Fastest supplier", "text"),
        ("status", "Status", "text"),
    ]
    out = {**out, "rows": rows}
    return ToolOutput(
        "lead_time_review", "Lead times", answer, [_table("Lead time per item", cols, rows)], None, [], [], out
    )


def inventory_balance(ctx: ToolContext, a: NoArgs) -> ToolOutput:
    out = _svc(ctx).balance(ctx.principal)
    s = out["summary"]
    parts = [f"{v} {k.replace('_', ' ')}" for k, v in sorted(s.items())]
    answer = "Inventory balance by item and warehouse: " + ", ".join(parts) + "."
    for t in out["transfers"][:2]:
        answer += f" Move {t['quantity']} {t['item_id']} from {t['source']} to {t['destination']} before buying."
    cols = [
        ("item_id", "Item", "text"),
        ("source", "From", "text"),
        ("destination", "To", "text"),
        ("quantity", "Quantity", "qty"),
    ]
    rows = [{**t, "uom": ""} for t in out["transfers"]]
    out = {**out, "summary": {**s, "transfers": len(rows)}}
    return ToolOutput(
        "inventory_balance",
        "Inventory balance",
        answer,
        [_table("Transfers to rebalance", cols, rows)] if rows else [],
        None,
        [{"code": "recommendation_only", "message": "No transfer or order is created."}],
        ["What do we need to buy?"],
        out,
    )


class FreeStockArgs(_Args):
    item_id: str | None = Field(default=None, min_length=1, max_length=64, description="Item; omit for all items")
    warehouse_id: str | None = Field(default=None, min_length=1, max_length=64, description="Only this warehouse")
    quantity: Decimal | None = Field(
        default=None, gt=0, le=Decimal("1e9"), description="Quantity of a new order, to say when it can be promised"
    )


def _q(v: Any) -> str:
    if v is None:
        return "unknown"
    return f"{Decimal(str(v)).normalize():f}"


def free_stock(ctx: ToolContext, a: FreeStockArgs) -> ToolOutput:
    svc = _svc(ctx)
    out = svc.stock_position(ctx.principal, item_id=a.item_id, warehouse_id=a.warehouse_id)
    rows = out["rows"]
    asof = f" Data as of {out['data_as_of'][:10]}." if out.get("data_as_of") else ""
    stale = (
        " This data is older than the freshness limit: it may not reflect recent transactions."
        if out.get("data_stale")
        else ""
    )
    failure = None
    if a.item_id:
        parts = []
        for r in rows:
            u = r["uom"]
            held = []
            if r["allocated"] is not None:
                if r["reserved_customer"] and r["reserved_customer"] != "0":
                    refs = ", ".join(
                        sorted({c["reference_id"] for c in r["reservations"] if c["kind"] == "customer_order"})
                    )
                    held.append(f"{_q(r['reserved_customer'])} for customer orders ({refs})")
                if r["reserved_production"] and r["reserved_production"] != "0":
                    refs = ", ".join(
                        sorted({c["reference_id"] for c in r["reservations"] if c["kind"] == "production_order"})
                    )
                    held.append(f"{_q(r['reserved_production'])} for production ({refs})")
                if r["reserved_other"] and r["reserved_other"] != "0":
                    held.append(f"{_q(r['reserved_other'])} for other purposes")
            not_usable = ", ".join(f"{_q(v)} {k.replace('_', ' ')}" for k, v in sorted(r["not_usable"].items()))
            s = f"{r['item_id']} at {r['warehouse_id']}: physical {_q(r['physical'])} {u}, usable {_q(r['usable'])}" + (
                f" ({not_usable} not usable)" if not_usable else ""
            )
            if r["allocated"] is None:
                s += "; allocated and free stock cannot be calculated (no reservation data from the source)"
                failure = "missing_source_data"
            else:
                s += f", allocated {_q(r['allocated'])}" + (f" ({'; '.join(held)})" if held else "")
                s += f", free {_q(r['free'])} {u}"
                if r["over_allocated"] and r["over_allocated"] != "0":
                    s += f" (over-allocated by {_q(r['over_allocated'])})"
                if r["atp_now"] is not None and r["atp_now"] != r["free"]:
                    s += (
                        f". Available for new orders now: {_q(max(Decimal(r['atp_now']), Decimal(0)))} {u}, after "
                        "unreserved demand and incoming supply"
                    )
                incoming = Decimal(r["incoming_purchase"]) + Decimal(r["incoming_production"])
                if incoming:
                    s += f"; {_q(incoming)} incoming"
            parts.append(s + ".")
        answer = " ".join(parts) if parts else f"No stock or commitments for {a.item_id}."
        if a.quantity and rows:
            able: list[tuple[str, Any]] = []
            unable: list[tuple[str, Any]] = []
            for r in rows:
                steps = r["atp_timeline"]
                when = (
                    next(
                        (
                            s["day"]
                            for k, s in enumerate(steps)
                            if min(Decimal(x["cumulative"]) for x in steps[k:]) >= a.quantity
                        ),
                        None,
                    )
                    if steps
                    else None
                )
                (able if when else unable).append((r["warehouse_id"], when))
            if able:
                answer += (
                    f" A new order for {_q(a.quantity)} can be promised without touching existing commitments "
                    + (", ".join(f"from {w} on {d}" for w, d in able))
                    + "."
                )
            if unable:
                answer += (
                    f" From {', '.join(w for w, _ in unable)} it cannot be covered by stock and planned supply on "
                    "record without breaking an existing commitment."
                )
    else:
        s = out["summary"]
        if not out["reservations_provided"]:
            failure = "missing_source_data"
            answer = (
                f"{s['positions']} item–warehouse positions found. Physical and usable stock are shown, but reservation "
                "data is not provided by the source, so allocated and free stock cannot be calculated."
            )
        else:
            answer = (
                f"{s['positions']} item–warehouse positions; {s['with_allocations']} have stock allocated to orders"
                + (f", and {s['over_allocated']} are over-allocated" if s["over_allocated"] else "")
                + ". Free stock is per item and unit, so it is listed by item rather than added up; name an item "
                "for its full breakdown."
            )
    answer += asof + stale
    cols = [
        ("item_id", "Item", "text"),
        ("warehouse_id", "Warehouse", "text"),
        ("physical", "Physical", "qty"),
        ("usable", "Usable", "qty"),
        ("allocated", "Allocated", "qty"),
        ("free", "Free", "qty"),
        ("incoming", "Incoming", "qty"),
        ("atp", "Available for new orders", "qty"),
    ]
    table = [
        {
            **r,
            "incoming": str(Decimal(r["incoming_purchase"]) + Decimal(r["incoming_production"])),
            "atp": None if r["atp_now"] is None else str(max(Decimal(r["atp_now"]), Decimal(0))),
        }
        for r in rows
    ]
    blocks = [_table("Stock position", cols, table)]
    uses = [{**u, "item_id": r["item_id"], "uom": r["uom"]} for r in rows for u in r["production_use"]]
    if uses:
        blocks.append(
            _table(
                "Production orders using this stock",
                [
                    ("production_order", "Production order", "text"),
                    ("item_id", "Component", "text"),
                    ("status", "Status", "text"),
                    ("remaining", "Still to issue", "qty"),
                    ("reserved", "Reserved", "qty"),
                    ("unreserved", "Not yet reserved", "qty"),
                    ("due", "Due", "date"),
                ],
                uses,
            )
        )
    gaps = sorted({g for r in rows for g in r["gaps"]})
    warnings = [{"code": "missing_source_data", "message": g} for g in gaps]
    out = {
        **out,
        "failure_type": failure,
        "summary": {
            **out["summary"],
            "rows": len(rows),
        },
    }
    return ToolOutput(
        "free_stock",
        "Stock position",
        answer,
        blocks,
        None,
        [*warnings, {"code": "definitions", "message": "Free = usable minus open reservations (each counted once)."}],
        ["Which production orders are using this material?", "What do I need to purchase?"],
        out,
    )


PLANNING_TOOLS = (
    ToolDef(
        "order_fulfilment",
        "Whether open customer orders can be delivered on time, from stock, open POs, approved alternates or new make/buy, with the reason for each delay.",
        OrderArgs,
        (Permission.INVENTORY_READ,),
        order_fulfilment,
    ),
    ToolDef(
        "material_plan",
        "Time-phased material requirements: what to buy or make, how much, release and need dates, from BOMs, stock and open supply.",
        ItemFilterArgs,
        (Permission.INVENTORY_READ,),
        material_plan,
    ),
    ToolDef(
        "bom_explosion",
        "Every component needed to make a quantity of an item, multi-level, with scrap and yield.",
        BomArgs,
        (Permission.INVENTORY_READ,),
        bom_explosion,
    ),
    ToolDef(
        "supplier_comparison",
        "Compare approved suppliers for an item before a PO: cost per unit needed, MOQ, lead time vs need date, quality and delivery record, under a ranking policy (balanced, urgent, lowest_cost, quality_critical).",
        SupplierArgs,
        (Permission.INVENTORY_READ, Permission.COST_READ),
        supplier_comparison,
    ),
    ToolDef(
        "customer_commitment",
        "Customer Commitment Protection: for a late customer order (by id, or the customer or product named), which supplier or split meets the customer date across supplier, receiving, production and shipping, what it costs versus the cheapest eligible offer, and the order value and penalties at stake.",
        CommitmentArgs,
        (Permission.INVENTORY_READ, Permission.COST_READ),
        customer_commitment,
    ),
    ToolDef(
        "free_stock",
        "Stock position for an item: physical, usable, allocated/reserved (customer and production orders), free and "
        "available-to-promise stock, incoming supply and the production orders using it. Use for free, allocated, "
        "committed, reserved or 'available for new orders' questions.",
        FreeStockArgs,
        (Permission.INVENTORY_READ,),
        free_stock,
    ),
    ToolDef(
        "purchase_plan",
        "Purchase plan: raw materials and parts still to buy for open customer orders, each with the recommended supplier, cost, order-by date and delivery against the need date.",
        NoArgs,
        (Permission.INVENTORY_READ, Permission.COST_READ),
        purchase_plan,
    ),
    ToolDef(
        "lead_time_review",
        "Lead time per item (production or delivery, plus receiving and inspection) next to supplier quotes; flags items with no lead time.",
        ItemFilterArgs,
        (Permission.INVENTORY_READ,),
        lead_time_review,
    ),
    ToolDef(
        "inventory_balance",
        "Inventory balance per warehouse: shortages ahead, stock below safety stock, spare stock, and transfers to rebalance before buying.",
        NoArgs,
        (Permission.INVENTORY_READ,),
        inventory_balance,
    ),
    ToolDef(
        "duplicate_items",
        "Item master records that may be duplicates, with the reasons; nothing is merged.",
        NoArgs,
        (Permission.INVENTORY_READ,),
        duplicate_items,
    ),
    ToolDef(
        "lifecycle_review",
        "Obsolescence review that never calls an item obsolete from inactivity alone (critical spares, BOM use, demand, superseded items).",
        NoArgs,
        (Permission.INVENTORY_READ,),
        lifecycle_review,
    ),
    ToolDef(
        "planning_scope",
        "For questions outside the built calculations (capacity, forecasting …): what can and cannot be calculated and what data is missing.",
        ScopeArgs,
        (Permission.INVENTORY_READ,),
        planning_scope,
    ),
)
