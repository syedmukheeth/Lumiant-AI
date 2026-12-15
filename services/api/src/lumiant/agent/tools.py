"""The agent's fixed tool catalog (ADR-0002). The model can only pick one of these and fill typed arguments;
every tool runs through the same validated, scope-injected, audited query path as the dashboard."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from lumiant.agent.context import ChatContext, HistoryTurn
from lumiant.analyses.below_reorder import BelowReorderFilters, run_below_reorder
from lumiant.analyses.concentration import run_concentration
from lumiant.analyses.risks import run_cost_comparison, run_data_quality, run_dormant, run_expiring
from lumiant.auth.permissions import Permission
from lumiant.auth.principal import Principal
from lumiant.core.errors import AppError
from lumiant.insights.engine import InsightService
from lumiant.metrics.service import MetricsService
from lumiant.query.plan import QueryPlan
from lumiant.query.results import QueryResult, to_json_value
from lumiant.query.service import QueryService

Block = dict[str, Any]


@dataclass
class ToolContext:
    query: QueryService
    principal: Principal
    context: ChatContext | None = None  # validated screen context (agent/context.py); narrows, never widens
    history: list[HistoryTurn] = field(default_factory=list)
    # Set only when an approved external provider can embed text (knowledge search); keyword search otherwise.
    embedder: Callable[[list[str], str], list[list[float]]] | None = None
    embed_key: str = "default"
    # This question's earlier tool results, in call order (`calculate` refers to them as c0, c1, …).
    prior: list[ToolOutput] = field(default_factory=list)
    question: str = ""  # the user's question as received (numbers the user typed may be used by `calculate`)


@dataclass
class ToolOutput:
    tool: str
    title: str
    answer: str
    blocks: list[Block] = field(default_factory=list)
    provenance: dict[str, Any] | None = None
    warnings: list[dict[str, str]] = field(default_factory=list)
    follow_ups: list[str] = field(default_factory=list)
    data: Any = None  # structured evidence used for grounding and (capped) model context
    ok: bool = True  # False when the tool did not run (denied, bad arguments, failed)
    index: int | None = None  # position in this question's calls; rows are cited as c<index>.r<row>.<field>


def ref_rows(output: ToolOutput) -> list[tuple[dict[str, Any], dict[str, str]]]:
    """The rows `calculate` can cite, in order: every table block's rows with each row's column kinds; an output
    with no table (e.g. `stock_by`, which draws bars) offers its bar rows instead, never both (no duplicates)."""
    out: list[tuple[dict[str, Any], dict[str, str]]] = []
    tables = [b for b in output.blocks if b.get("type") == "table"]
    for block in tables:
        kinds = {c["key"]: c.get("kind", "text") for c in block.get("columns", [])}
        out += [(row, kinds) for row in block.get("rows", [])]
    if not tables:
        for block in output.blocks:
            if block.get("type") == "bar":
                kinds = {str(block.get("value_key")): str(block.get("kind", "text"))}
                out += [(row, kinds) for row in block.get("rows", [])]
    return out


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NoArgs(_Args):
    pass


class ItemArgs(_Args):
    item_id: str = Field(min_length=1, max_length=64, description="Exact item id from the item master")


class CostArgs(ItemArgs):
    warehouse_id: str = Field(min_length=1, max_length=64, description="Exact warehouse id")


FilterCode = Annotated[str, StringConstraints(min_length=1, max_length=64, pattern=r"^[^\x00-\x1f\x7f]+$")]


class NarrowArgs(_Args):
    """Optional filters that narrow a result to what the user is looking at. Scope is still injected server-side."""

    warehouse_id: FilterCode | None = Field(default=None, description="Only this warehouse")
    location_id: FilterCode | None = Field(default=None, description="Only this storage location")
    item_group: FilterCode | None = Field(default=None, description="Only this item group")
    stage: FilterCode | None = Field(default=None, description="Only this inventory stage")
    stock_status: FilterCode | None = Field(default=None, description="Only this stock status, e.g. quality_inspection")
    abc_class: FilterCode | None = Field(
        default=None, description="Only this ABC class as assigned in the source, e.g. A"
    )


class StockByArgs(NarrowArgs):
    dimension: str = Field(pattern=r"^(warehouse|location|item_group|stage|abc|stock_status)$", description="Grouping")
    measure: str = Field(default="value", pattern=r"^(value|quantity)$", description="Value needs cost access")
    only: list[FilterCode] = Field(
        default_factory=list, max_length=5, description="Compare only these values of the grouping (2-5 ids)"
    )


class TopArgs(NarrowArgs):
    limit: int = Field(default=10, ge=1, le=50)


class ConcentrationArgs(NarrowArgs):
    target_pct: int = Field(default=80, ge=50, le=95, description="Share of value to explain, in percent")


class WarehouseArgs(_Args):
    warehouse_id: FilterCode | None = Field(default=None, description="Only this warehouse (inside the user's scope)")


class DaysArgs(WarehouseArgs):
    days: int = Field(default=270, ge=1, le=3650, description="Window in days")


def _in_wh(warehouse_id: str | None) -> str:
    return f" in warehouse {warehouse_id}" if warehouse_id else ""


@dataclass(frozen=True)
class ToolDef:
    name: str
    description: str
    args: type[_Args]
    permissions: tuple[Permission, ...]
    run: Callable[[ToolContext, Any], ToolOutput]

    def schema(self) -> dict[str, Any]:
        return {"name": self.name, "description": self.description, "input_schema": self.args.model_json_schema()}


def _warn(result: QueryResult) -> list[dict[str, str]]:
    return [w.__dict__ for w in result.warnings if w.code not in ("auto_grouped",)]


def _col(key: str, label: str, kind: str = "text") -> dict[str, str]:
    return {"key": key, "label": label, "kind": kind}


def _amount(value: Any, places: int = 2) -> str:
    """Display form of a money amount: '1128850.11776790' -> '1,128,850.12'. The exact value stays in the results,
    and the grounding check accepts this rounding of it."""
    try:
        d = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return str(value)
    if not d.is_finite():
        return str(value)
    return f"{d.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP):,.{places}f}"


def _quantity(value: Any) -> str:
    """Display form of a quantity: '258107.0000' -> '258,107', '0.0890' -> '0.089' (at most three decimals)."""
    try:
        d = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return str(value)
    if not d.is_finite():
        return str(value)
    q = d.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
    text = f"{q:,.3f}".rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def _money(currency: Any, value: Any, places: int = 2) -> str:
    return f"{currency or ''} {_amount(value, places)}".strip()


def _first_money(rows: list[dict[str, Any]], key: str) -> str:
    return _money(rows[0].get("currency", ""), rows[0][key])


# ------------------------------------------------------------------------------------------ item lookup
def find_items(ctx: ToolContext, text: str, limit: int = 6) -> list[dict[str, Any]]:
    """Fuzzy item lookup over code and description (case-insensitive substring). Scope rules still apply."""
    plan = QueryPlan.model_validate(
        {
            "dataset": "item",
            "dimensions": ["item_id", "item_code", "description"],
            "filters": [
                {
                    "any": [
                        {"field": "item_id", "op": "eq", "value": text},
                        {"field": "item_code", "op": "contains", "value": text},
                        {"field": "description", "op": "contains", "value": text},
                    ]
                }
            ],
            "limit": limit,
        }
    )
    return ctx.query.run_plan(plan, ctx.principal, action="agent:resolve_item").rows


# Display-only fields a tenant may not map (an SAP extract without T001W has plant ids but no plant names).
_OPTIONAL_REFS = {"name", "warehouse.name"}


def _mapped(ctx: ToolContext, dataset: str, dims: list[str]) -> list[str]:
    """The dimensions this tenant can serve: optional display fields that are not mapped are left out."""
    mapping = ctx.query.mapping(ctx.principal.tenant_id)
    return [d for d in dims if d not in _OPTIONAL_REFS or mapping.has_ref(dataset, d)]


def visible_warehouses(ctx: ToolContext) -> list[dict[str, Any]]:
    dims = _mapped(ctx, "warehouse", ["warehouse_id", "name"])
    plan = QueryPlan.model_validate({"dataset": "warehouse", "dimensions": dims})
    return ctx.query.run_plan(plan, ctx.principal, action="agent:resolve_warehouse").rows


# ------------------------------------------------------------------------------------------ handlers
def stock_position(ctx: ToolContext, a: ItemArgs) -> ToolOutput:
    plan = QueryPlan.model_validate(
        {
            "dataset": "stock_balance",
            "dimensions": _mapped(ctx, "stock_balance", ["warehouse_id", "warehouse.name"]),
            "measures": [{"field": "quantity", "agg": "sum", "alias": "qty"}],
            "filters": [
                {"field": "item_id", "op": "eq", "value": a.item_id},
                {"field": "quantity", "op": "gt", "value": "0"},
            ],
            "order_by": [{"field": "qty", "direction": "desc"}],
        }
    )
    res = ctx.query.run_plan(plan, ctx.principal, action="agent:stock_position")
    payload = res.payload()
    rows = payload["data"]
    if not rows:
        answer = f"I found no stock of item {a.item_id} in the warehouses you can see."
    else:
        top = rows[0]
        answer = (
            f"Item {a.item_id} is held in {len(rows)} warehouse{'s' if len(rows) != 1 else ''}. "
            f"The largest holding is {_quantity(top['qty'])} {top['uom']} in "
            + (
                f"{top['warehouse.name']} ({top['warehouse_id']})."
                if top.get("warehouse.name")
                else f"warehouse {top['warehouse_id']}."
            )
        )
    named = "warehouse.name" in plan.dimensions
    block = {
        "type": "table",
        "title": f"Stock of {a.item_id} by warehouse",
        "columns": [
            _col("warehouse_id", "Warehouse"),
            *([_col("warehouse.name", "Name")] if named else []),
            _col("qty", "On hand", "qty"),
        ],
        "rows": rows,
    }
    return ToolOutput(
        "stock_position", "Stock position", answer, [block], payload["provenance"], _warn(res), data=payload
    )


_DIMS = {
    "warehouse": (["warehouse_id", "warehouse.name"], "warehouse.name", "Warehouse"),
    "location": (["location_id"], "location_id", "Storage location"),
    "item_group": (["item.item_group"], "item.item_group", "Item group"),
    "stage": (["item.inventory_stage"], "item.inventory_stage", "Stage"),
    "abc": (["item.abc_class"], "item.abc_class", "ABC class (assigned)"),
    "stock_status": (["stock_status"], "stock_status", "Stock status"),
}
# The field each grouping filters on (for `only`) and each narrowing argument maps to.
_KEY = {
    "warehouse": "warehouse_id",
    "location": "location_id",
    "item_group": "item.item_group",
    "stage": "item.inventory_stage",
    "abc": "item.abc_class",
    "stock_status": "stock_status",
}
_NARROW = {
    "warehouse_id": ("warehouse_id", "warehouse"),
    "location_id": ("location_id", "storage location"),
    "item_group": ("item.item_group", "item group"),
    "stage": ("item.inventory_stage", "stage"),
    "stock_status": ("stock_status", "stock status"),
    "abc_class": ("item.abc_class", "ABC class"),
}


def narrow_filters(a: NarrowArgs) -> tuple[list[dict[str, Any]], str]:
    """Filters for the narrowing arguments that are set, and a phrase for the answer ("in warehouse 1100")."""
    filters, parts = [], []
    for arg, (field_ref, label) in _NARROW.items():
        value = getattr(a, arg)
        if value is not None:
            filters.append({"field": field_ref, "op": "eq", "value": value})
            parts.append(f"{label} {value}")
    return filters, (" in " + " and ".join(parts)) if parts else ""


def stock_by(ctx: ToolContext, a: StockByArgs) -> ToolOutput:
    dims, label_key, label = _DIMS[a.dimension]
    dims = _mapped(ctx, "stock_balance", dims)
    if label_key not in dims:
        label_key = dims[0]  # e.g. plant id when the tenant has no plant names
    valued = a.measure == "value"
    if valued and not ctx.principal.has(Permission.COST_READ):
        raise AppError("forbidden_field", "Your role cannot view inventory values; I can show quantities instead.", 403)
    measure = {"field": "stock_value" if valued else "quantity", "agg": "sum", "alias": "total"}
    filters, where = narrow_filters(a)
    if a.only:
        filters.append({"field": _KEY[a.dimension], "op": "in", "value": list(dict.fromkeys(a.only))})
    plan = QueryPlan.model_validate(
        {
            "dataset": "stock_balance",
            "dimensions": dims,
            "measures": [measure],
            "filters": filters,
            "order_by": [{"field": "total", "direction": "desc"}],
            "limit": 50,
        }
    )
    res = ctx.query.run_plan(plan, ctx.principal, action="agent:stock_by")
    payload = res.payload()
    rows = payload["data"]
    unit_key = "currency" if valued else "uom"
    kind = "money" if valued else "qty"
    if not rows:
        answer = f"There is no stock{where} in your scope."
    else:
        top = rows[0]
        units = sorted({str(r[unit_key]) for r in rows})
        shown = _money(top[unit_key], top["total"]) if valued else f"{_quantity(top['total'])} {top[unit_key]}"
        name = top.get(label_key) or (top.get("warehouse_id") if a.dimension == "warehouse" else None)
        subject = name or f"Stock with no {label.lower()} set"
        holds = f"holds the most {'value' if valued else 'stock'}{where}: {shown}"
        answer = f"Of the selected {label.lower()}s, {subject} {holds}." if a.only else f"{subject} {holds}."
        if len(units) > 1:
            answer += f" Results are shown separately per {'currency' if valued else 'unit'} ({', '.join(units)}) and never added together."
    blocks = [
        {
            "type": "bar",
            "title": f"{'Value' if valued else 'Quantity'} by {label.lower()}{where}",
            "label_key": label_key,
            "value_key": "total",
            "kind": kind,
            "unit_key": unit_key,
            "rows": rows,
        }
    ]
    follow = ["Show the highest-value items"] if valued else []
    return ToolOutput(
        "stock_by", "Stock by " + label.lower(), answer, blocks, payload["provenance"], _warn(res), follow, payload
    )


def top_value_items(ctx: ToolContext, a: TopArgs) -> ToolOutput:
    filters, where = narrow_filters(a)
    plan = QueryPlan.model_validate(
        {
            "dataset": "stock_balance",
            "dimensions": ["item_id", "item.item_code", "item.description"],
            "measures": [{"field": "stock_value", "agg": "sum", "alias": "value"}],
            "filters": filters,
            "order_by": [{"field": "value", "direction": "desc"}],
            "limit": a.limit,
        }
    )
    res = ctx.query.run_plan(plan, ctx.principal, action="agent:top_value_items")
    payload = res.payload()
    rows = payload["data"]
    answer = (
        f"The highest-value item{where} is {rows[0]['item.item_code']} ({rows[0]['item.description']}) at {_first_money(rows, 'value')}."
        if rows
        else f"There are no valued items{where} in your scope."
    )
    block = {
        "type": "table",
        "title": f"Top {len(rows)} items by on-hand value{where}",
        "columns": [
            _col("item.item_code", "Item"),
            _col("item.description", "Description"),
            _col("value", "Value", "money"),
        ],
        "rows": rows,
    }
    return ToolOutput(
        "top_value_items", "Highest-value items", answer, [block], payload["provenance"], _warn(res), data=payload
    )


def _analysis_output(
    tool: str, title: str, res: QueryResult, columns: list[dict[str, str]], answer: str, follow: list[str] | None = None
) -> ToolOutput:
    payload = res.payload()
    block = {"type": "table", "title": title, "columns": columns, "rows": payload["data"]}
    return ToolOutput(tool, title, answer, [block], payload["provenance"], _warn(res), follow or [], payload)


_ITEM = _col("item_code", "Item")
_DESC = _col("description", "Description")


def below_reorder(ctx: ToolContext, a: WarehouseArgs) -> ToolOutput:
    filters = BelowReorderFilters(warehouses=(a.warehouse_id,) if a.warehouse_id else ())
    res = run_below_reorder(ctx.query, ctx.principal, filters, limit=15, offset=0)
    s = res.summary or {}
    rows = res.payload()["data"]
    answer = (
        f"{s['flagged']} item–warehouse pairs{_in_wh(a.warehouse_id)} ({s.get('distinct_items', s['flagged'])} "
        "distinct items) are below their reorder level."
    )
    if rows:
        r = rows[0]
        answer += (
            f" The lowest coverage is {r['item_code']} in {r['warehouse_id']}: {_quantity(r['on_hand'])} on hand "
            f"against a reorder level of {_quantity(r['reorder_level'])}."
        )
        if len(rows) < s["flagged"]:
            answer += f" The table shows the {len(rows)} with the lowest coverage, out of {s['flagged']}."
    if s.get("pairs_without_policy"):
        answer += f" {s['pairs_without_policy']} stocked pairs have no reorder policy, so they cannot be assessed."
    cols = [
        _ITEM,
        _DESC,
        _col("warehouse_id", "Warehouse"),
        _col("on_hand", "On hand", "qty"),
        _col("reorder_level", "Reorder level", "qty"),
        _col("shortfall", "Shortfall", "qty"),
    ]
    return _analysis_output(
        "below_reorder", "Items below reorder level", res, cols, answer, ["Which items are in excess?"]
    )


class NearReorderArgs(WarehouseArgs):
    within_pct: Decimal | None = Field(
        default=None,
        gt=0,
        le=100,
        description="Proximity: on hand at or above the reorder level but within this % above it. Omit to use the "
        "organisation's configured rule.",
    )


def near_reorder(ctx: ToolContext, a: NearReorderArgs) -> ToolOutput:
    policy = ctx.query.tenants.get(ctx.principal.tenant_id).policies.reorder_near_pct
    pct = a.within_pct or policy
    if pct is None:
        raise AppError(
            "clarification_needed",
            "Your organisation has no 'nearing reorder' rule configured. Say how close counts, for example "
            "'within 10% of the reorder level'.",
            422,
        )
    filters = BelowReorderFilters(warehouses=(a.warehouse_id,) if a.warehouse_id else ())
    res = run_below_reorder(ctx.query, ctx.principal, filters, limit=15, offset=0, mode="near", near_pct=pct)
    below = run_below_reorder(ctx.query, ctx.principal, filters, limit=1, offset=0).summary or {}
    s = res.summary or {}
    rows = res.payload()["data"]
    source = "the proximity you asked for" if a.within_pct else "your organisation's configured rule"
    shown = f"{pct.normalize():f}"
    answer = (
        f"{s['flagged']} item–warehouse pairs{_in_wh(a.warehouse_id)} ({s['distinct_items']} distinct items) are "
        f"nearing their reorder level: on hand is at or within {shown}% above the level ({source})."
    )
    if rows:
        r = rows[0]
        answer += (
            f" Closest is {r['item_code']} in {r['warehouse_id']}: {_quantity(r['on_hand'])} on hand against a reorder "
            f"level of {_quantity(r['reorder_level'])}."
        )
        if len(rows) < s["flagged"]:
            answer += f" The table shows the {len(rows)} closest, out of {s['flagged']}."
    if below.get("flagged"):
        answer += f" Separately, {below['flagged']} pairs are already below their reorder level."
    if s.get("pairs_without_policy"):
        answer += f" {s['pairs_without_policy']} stocked pairs have no reorder policy, so they cannot be assessed."
    cols = [
        _ITEM,
        _DESC,
        _col("warehouse_id", "Warehouse"),
        _col("on_hand", "On hand", "qty"),
        _col("reorder_level", "Reorder level", "qty"),
        _col("headroom", "Above reorder level by", "qty"),
    ]
    return _analysis_output(
        "near_reorder",
        f"Items within {shown}% of their reorder level",
        res,
        cols,
        answer,
        ["Which items are already below reorder level?", "What do I need to purchase?"],
    )


def excess_stock(ctx: ToolContext, a: WarehouseArgs) -> ToolOutput:
    filters = BelowReorderFilters(warehouses=(a.warehouse_id,) if a.warehouse_id else ())
    res = run_below_reorder(ctx.query, ctx.principal, filters, limit=15, offset=0, mode="excess")
    s = res.summary or {}
    rows = res.payload()["data"]
    answer = f"{s['flagged']} item–warehouse pairs{_in_wh(a.warehouse_id)} hold more than their maximum stock policy."
    if rows:
        answer += (
            f" The largest is {rows[0]['item_code']} in {rows[0]['warehouse_id']}: {_quantity(rows[0]['on_hand'])} on "
            f"hand against a maximum of {_quantity(rows[0]['max_stock'])}."
        )
    cols = [
        _ITEM,
        _DESC,
        _col("warehouse_id", "Warehouse"),
        _col("on_hand", "On hand", "qty"),
        _col("max_stock", "Maximum", "qty"),
        _col("excess", "Excess", "qty"),
    ]
    return _analysis_output("excess_stock", "Excess stock", res, cols, answer)


def dormant(ctx: ToolContext, a: DaysArgs) -> ToolOutput:
    res = run_dormant(ctx.query, ctx.principal, days=a.days, limit=15, offset=0, warehouse_id=a.warehouse_id)
    s = res.summary or {}
    answer = f"{s['flagged']} item–warehouse pairs{_in_wh(a.warehouse_id)} have stock but no issue in the last {a.days} days (as of {s['as_of']})."
    cols = [
        _ITEM,
        _DESC,
        _col("warehouse_id", "Warehouse"),
        _col("on_hand", "On hand", "qty"),
        _col("last_issue", "Last issue", "date"),
        _col("days_since_issue", "Days idle", "int"),
    ]
    return _analysis_output("dormant", f"Stock with no issue in {a.days} days", res, cols, answer)


def _lots(n: int) -> str:
    return f"{n} lot" if n == 1 else f"{n} lots"


def _lines(n: int) -> str:
    return f"{n} stock line" if n == 1 else f"{n} stock lines"


def expiring_lots(ctx: ToolContext, a: DaysArgs) -> ToolOutput:
    res = run_expiring(ctx.query, ctx.principal, days=min(a.days, 3650), limit=15, warehouse_id=a.warehouse_id)
    s = res.summary or {}
    answer = (
        f"{_lots(s['expired_lots'])} on hand{_in_wh(a.warehouse_id)} {'has' if s['expired_lots'] == 1 else 'have'} already expired "
        f"({_lines(s['expired'])}) and {s['expiring_lots']} more {'expires' if s['expiring_lots'] == 1 else 'expire'} "
        f"within {a.days} days ({_lines(s['expiring'])})."
    )
    if res.truncated:
        answer += f" The table shows the first {len(res.rows)}."
    cols = [
        _col("item.item_code", "Item"),
        _col("warehouse_id", "Warehouse"),
        _col("lot_id", "Lot"),
        _col("quantity", "Quantity", "qty"),
        _col("lot.expiry_date", "Expires", "date"),
        _col("days_to_expiry", "Days left", "int"),
    ]
    return _analysis_output("expiring_lots", "Lots nearing or past expiry", res, cols, answer)


def data_quality(ctx: ToolContext, a: NoArgs) -> ToolOutput:
    dq = run_data_quality(ctx.query, ctx.principal)
    issues = [c for c in dq["checks"] if c["status"] == "issue"]
    answer = (
        f"{len(issues)} of {len(dq['checks'])} master-data checks found gaps among {dq['total_items']} items."
        if issues
        else f"No gaps found by the {len(dq['checks'])} master-data checks."
    )
    if issues:
        worst = max(issues, key=lambda c: c["count"] or 0)
        answer += f" The largest is: {worst['title']} ({worst['count']})."
    rows = [{"check": c["title"], "status": c["status"], "count": c["count"]} for c in dq["checks"]]
    block = {
        "type": "table",
        "title": "Master-data checks",
        "columns": [_col("check", "Check"), _col("status", "Status"), _col("count", "Count", "int")],
        "rows": rows,
    }
    return ToolOutput(
        "data_quality",
        "Master-data quality",
        answer,
        [block],
        None,
        dq["warnings"],
        # The counts the sentence states are evidence too, so the grounding check can trace them.
        data={"checks": rows, "total_items": dq["total_items"], "issues": len(issues), "checks_run": len(rows)},
    )


def cost_comparison(ctx: ToolContext, a: CostArgs) -> ToolOutput:
    res = run_cost_comparison(ctx.query, ctx.principal, item_id=a.item_id, warehouse_id=a.warehouse_id)
    m, cur = res["methods"], res["currency"] or ""
    rows = []
    for key, label in (("moving_weighted_average", "Moving weighted average"), ("fifo", "FIFO (remaining layers)")):
        if m.get(key):
            rows.append({"method": label, "unit_cost": m[key]["unit_cost"], "value": m[key]["value"], "currency": cur})
    if m.get("latest_receipt_cost"):
        rows.append(
            {
                "method": "Latest receipt cost",
                "unit_cost": m["latest_receipt_cost"]["unit_cost"],
                "value": None,
                "currency": cur,
            }
        )
    if m.get("latest_valid_purchase_price"):
        rows.append(
            {
                "method": "Latest valid purchase price",
                "unit_cost": m["latest_valid_purchase_price"]["unit_price"],
                "value": None,
                "currency": cur,
            }
        )
    src = m["source_valuation"]
    rows.append({"method": "Source valuation", "unit_cost": src["unit_cost"], "value": src["value"], "currency": cur})
    # Unit costs keep four decimals: source prices carry four.
    parts = [f"{r['method'].lower()} {_money(cur, r['unit_cost'], 4)}" for r in rows if r["unit_cost"]]
    answer = f"For item {a.item_id} in {a.warehouse_id}: " + "; ".join(parts) + "."
    rec = res["reconciliation"]
    if rec["status"] == "match":
        answer += " The recomputed average matches the source valuation."
    elif rec["status"] == "differs":
        answer += (
            f" The recomputed average differs from the source valuation by "
            f"{_money(cur, rec['difference_unit_cost'], 4)} per unit."
        )
    block = {
        "type": "table",
        "title": "Cost comparison (draft definitions)",
        "columns": [_col("method", "Method"), _col("unit_cost", "Unit cost", "money"), _col("value", "Value", "money")],
        "rows": rows,
    }
    return ToolOutput(
        "cost_comparison", "Cost comparison", answer, [block], res["provenance"], res["warnings"], data=res
    )


def special_storage(ctx: ToolContext, a: NoArgs) -> ToolOutput:
    plan = QueryPlan.model_validate(
        {
            "dataset": "item",
            "dimensions": [
                "item_code",
                "description",
                "item_group",
                "storage_temp_min",
                "storage_temp_max",
                "flammability_class",
            ],
            "filters": [
                {
                    "any": [
                        {"field": "storage_temp_min", "op": "is_not_null"},
                        {"field": "flammability_class", "op": "is_not_null"},
                    ]
                }
            ],
            "order_by": [{"field": "item_code"}],
            "limit": 15,
        }
    )
    res = ctx.query.run_plan(plan, ctx.principal, action="agent:special_storage", with_total=True)
    payload = res.payload()
    total = payload["page"]["total"]
    answer = (
        f"{total} items have recorded special storage requirements (a temperature range or a flammability class). "
        "This only reflects what is recorded in the item master; I do not infer requirements from item names."
    )
    cols = [
        _col("item_code", "Item"),
        _col("description", "Description"),
        _col("storage_temp_min", "Min °C", "int"),
        _col("storage_temp_max", "Max °C", "int"),
        _col("flammability_class", "Flammability"),
    ]
    block = {
        "type": "table",
        "title": "Items with recorded storage requirements",
        "columns": cols,
        "rows": payload["data"],
    }
    return ToolOutput(
        "special_storage", "Special storage", answer, [block], payload["provenance"], _warn(res), data=payload
    )


def inventory_summary(ctx: ToolContext, a: NoArgs) -> ToolOutput:
    """Totals from the same catalog metrics as the Overview cards: value per currency (cost access only), distinct items
    in stock and stock lines. Currencies are listed separately, never added."""
    metrics = MetricsService(ctx.query)
    can_cost = ctx.principal.has(Permission.COST_READ)
    _, items_res = metrics.run("items_in_stock", ctx.principal)
    _, lines_res = metrics.run("stock_lines", ctx.principal)
    items = items_res.rows[0]["items"] if items_res.rows else 0
    lines = lines_res.rows[0]["lines"] if lines_res.rows else 0
    blocks: list[Block] = []
    warnings: list[dict[str, str]] = _warn(items_res) + _warn(lines_res)
    data: dict[str, Any] = {"items_in_stock": to_json_value(items), "stock_lines": to_json_value(lines)}
    provenance = items_res.payload()["provenance"]
    counts = f"{_quantity(items)} items in stock across {_quantity(lines)} stock lines"
    if can_cost:
        _, value_res = metrics.run("inventory_value_total", ctx.principal)
        payload = value_res.payload()
        values = [r for r in payload["data"] if r.get("value") is not None]
        data["value"] = values
        provenance = payload["provenance"]
        warnings += _warn(value_res)
        if values:
            shown = " and ".join(_money(r.get("currency"), r["value"]) for r in values)
            answer = f"Your inventory is worth {shown}, with {counts}."
            if len(values) > 1:
                answer += " Currencies are shown separately and never added together."
        else:
            answer = f"There is no valued stock in your scope; you have {counts}."
        blocks.append(
            {
                "type": "table",
                "title": "Inventory value",
                "columns": [_col("currency", "Currency"), _col("value", "Value", "money")],
                "rows": values,
            }
        )
    else:
        answer = f"You have {counts}. Your role cannot view inventory values."
    blocks.append(
        {
            "type": "table",
            "title": "Stock counts",
            "columns": [_col("measure", "Measure"), _col("count", "Count", "int")],
            "rows": [
                {"measure": "Items in stock", "count": data["items_in_stock"]},
                {"measure": "Stock lines", "count": data["stock_lines"]},
            ],
        }
    )
    follow = ["Show inventory value by warehouse"] if can_cost else ["Show stock by warehouse"]
    return ToolOutput("inventory_summary", "Inventory summary", answer, blocks, provenance, warnings, follow, data)


def concentration(ctx: ToolContext, a: ConcentrationArgs) -> ToolOutput:
    filters, where = narrow_filters(a)
    res = run_concentration(ctx.query, ctx.principal, filters=filters, target_pct=a.target_pct)
    sentences = []
    for c in res["currencies"]:
        if c["complete"]:
            sentences.append(
                f"{c['items_for_target']} of {c['stocked_items']} stocked items ({c['items_for_target_pct']}%) hold "
                f"{c['target_pct']}% of the {c['currency']} value{where}; the top 10 hold {c['top10_share_pct']}%."
            )
        else:
            sentences.append(
                f"More than {c['ranked_rows']} items are needed to reach {c['target_pct']}% of the {c['currency']} "
                f"value{where} (results are capped at {res['row_cap']} items); the top 10 hold {c['top10_share_pct']}%."
            )
    answer = " ".join(sentences) if sentences else f"There is no valued stock{where} in your scope."
    rows = [{k: to_json_value(v) for k, v in r.items()} for r in res["top"]]
    block = {
        "type": "table",
        "title": f"Highest-value items and cumulative share{where}",
        "columns": [
            _col("item_code", "Item"),
            _col("description", "Description"),
            _col("value", "Value", "money"),
            _col("share_pct", "Share %", "pct"),
            _col("cumulative_pct", "Cumulative %", "pct"),
        ],
        "rows": rows,
    }
    data = {
        "currencies": [{k: to_json_value(v) for k, v in c.items()} for c in res["currencies"]],
        "rows": rows,
        "row_cap": res["row_cap"],
        "top_n": 10,
    }
    return ToolOutput(
        "concentration",
        "Value concentration",
        answer,
        [block],
        res["provenance"],
        res["warnings"],
        ["Show inventory value by warehouse"],
        data,
    )


def insights(ctx: ToolContext, a: NoArgs) -> ToolOutput:
    feed = InsightService(ctx.query).feed(ctx.principal, fresh=True)
    items, gaps, failed = feed["insights"], feed["gaps"], feed["failed"]
    if items:
        answer = f"I found {len(items)} things worth a look. The most important: {items[0]['title']}."
    elif failed:
        answer = "I could not check your data, so I can't say whether anything needs attention."
    else:
        answer = "Nothing stands out in the analyses available for your data."
    if gaps:
        answer += f" {len(gaps)} more checks need data that is not loaded yet."
    warnings: list[dict[str, str]] = []
    if failed:
        message = f"{len(failed)} of the checks could not run, so this picture is incomplete: " + ", ".join(
            f["label"] for f in failed
        )
        if items:
            answer += " " + message + "."
        warnings.append({"code": "insights_incomplete", "message": message})
    block = {
        "type": "table",
        "title": "Insights",
        "columns": [_col("severity", "Severity"), _col("title", "Insight"), _col("detail", "Detail")],
        "rows": [{"severity": i["severity"], "title": i["title"], "detail": i["detail"]} for i in items],
    }
    prov = next((i["provenance"] for i in items if i.get("provenance")), None)
    return ToolOutput(
        "insights",
        "Insights",
        answer,
        [block],
        prov,
        warnings,
        [i["ask"] for i in items[:3]],
        {"insights": items, "gaps": gaps, "gap_count": len(gaps), "failed_count": len(failed)},
        ok=not failed,
    )


TOOLS: dict[str, ToolDef] = {
    t.name: t
    for t in (
        ToolDef(
            "inventory_summary",
            "Overall totals: inventory value per currency (needs cost access), distinct items in stock and stock lines.",
            NoArgs,
            (Permission.INVENTORY_READ, Permission.DASHBOARD_READ),
            inventory_summary,
        ),
        ToolDef(
            "stock_position",
            "On-hand quantity of one item by warehouse.",
            ItemArgs,
            (Permission.INVENTORY_READ,),
            stock_position,
        ),
        ToolDef(
            "stock_by",
            "Stock value or quantity grouped by warehouse, storage location, item group, stage, assigned ABC class or "
            "stock status; optional filters narrow it, and `only` compares 2-5 chosen values of the grouping.",
            StockByArgs,
            (Permission.INVENTORY_READ,),
            stock_by,
        ),
        ToolDef(
            "top_value_items",
            "The highest-value items by on-hand value, optionally within a warehouse, location, group, stage or status.",
            TopArgs,
            (Permission.INVENTORY_READ, Permission.COST_READ),
            top_value_items,
        ),
        ToolDef(
            "below_reorder",
            "Items ALREADY BELOW their customer-defined reorder level.",
            WarehouseArgs,
            (Permission.INVENTORY_READ,),
            below_reorder,
        ),
        ToolDef(
            "near_reorder",
            "Items NEARING (approaching, close to) their reorder level: at or above it but within a proximity %. "
            "Not the same as below. Uses the organisation's configured rule unless the user states a %.",
            NearReorderArgs,
            (Permission.INVENTORY_READ,),
            near_reorder,
        ),
        ToolDef(
            "excess_stock",
            "Items above their customer-defined maximum stock.",
            WarehouseArgs,
            (Permission.INVENTORY_READ,),
            excess_stock,
        ),
        ToolDef(
            "dormant",
            "Stock with no issue movement within a number of days.",
            DaysArgs,
            (Permission.INVENTORY_READ,),
            dormant,
        ),
        ToolDef(
            "expiring_lots",
            "Lots on hand that are expired or expire within a number of days.",
            DaysArgs,
            (Permission.INVENTORY_READ,),
            expiring_lots,
        ),
        ToolDef("data_quality", "Master-data completeness checks.", NoArgs, (Permission.INVENTORY_READ,), data_quality),
        ToolDef(
            "cost_comparison",
            "Compare costing methods for one item in one warehouse.",
            CostArgs,
            (Permission.INVENTORY_READ, Permission.COST_READ),
            cost_comparison,
        ),
        ToolDef(
            "concentration",
            "How few items hold most of the on-hand value (Pareto), per currency.",
            ConcentrationArgs,
            (Permission.INVENTORY_READ, Permission.COST_READ),
            concentration,
        ),
        ToolDef(
            "insights",
            "A ranked list of the most important findings across the available analyses.",
            NoArgs,
            (Permission.INVENTORY_READ,),
            insights,
        ),
        ToolDef(
            "special_storage",
            "Items with recorded special storage requirements.",
            NoArgs,
            (Permission.INVENTORY_READ,),
            special_storage,
        ),
    )
}


def tools_for(principal: Principal) -> list[ToolDef]:
    """Only tools the principal may use are ever shown to a model."""
    return [t for t in TOOLS.values() if all(principal.has(p) for p in t.permissions)]


def decimal_sum(rows: list[dict[str, Any]], key: str) -> Decimal:
    return sum((Decimal(str(r[key])) for r in rows), Decimal(0))


# Planning tools live in their own module (they call lumiant.planning); registered here so TOOLS stays the one list.
from lumiant.agent.planning_tools import PLANNING_TOOLS  # noqa: E402

TOOLS.update({t.name: t for t in PLANNING_TOOLS})  # type: ignore[has-type]

# Data and knowledge tools register themselves into TOOLS when their module finishes loading, whichever of the
# two modules is imported first; importing them here guarantees they are loaded with the catalog.
import lumiant.agent.analysis_tools  # noqa: E402
import lumiant.agent.calc_tools  # noqa: E402
import lumiant.agent.data_tools  # noqa: E402
import lumiant.agent.knowledge_tools  # noqa: E402
import lumiant.agent.levers_tools  # noqa: E402, F401
