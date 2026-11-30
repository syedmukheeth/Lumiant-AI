"""Three procurement views built on one MRP run: what to buy (and from whom), lead times per item, inventory balance.

- `purchase_plan`: every planned *buy* order (the raw materials and bought parts still missing for open customer
  orders, net of stock, open POs and approved alternates), each with the supplier the comparison engine recommends,
  its cost, delivery date against the need date, and the customer orders it serves. Recommendation only.
- `lead_times`: the lead time used for planning per item and warehouse (production or delivery, plus receiving and
  inspection), next to every supplier's quoted lead time, with gaps flagged. A missing lead time is never zero.
- `balance`: per item and warehouse, usable stock against safety stock, projected shortage and spare stock, with
  transfer suggestions from warehouses that hold spare to those that are short, before anything is bought.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from lumiant.planning.model import (
    ZERO,
    DeliveryRecord,
    PlanningData,
    PriceRecord,
    Supplier,
    SupplierOffer,
    SupplierPolicy,
)
from lumiant.planning.mrp import MrpResult
from lumiant.planning.suppliers import compare_suppliers
from lumiant.planning.transfers import surplus

# ------------------------------------------------------------------------------------------------ purchase plan


@dataclass
class PurchaseLine:
    planned_order: str
    item_id: str
    description: str
    warehouse_id: str
    quantity: Decimal
    need: date
    release: date | None
    release_overdue: bool
    for_orders: list[str]
    supplier_id: str | None = None
    supplier_name: str = ""
    unit_cost: Decimal | None = None
    total_cost: Decimal | None = None
    currency: str = ""
    earliest_delivery: date | None = None
    meets_need_date: bool | None = None
    eligible_suppliers: int = 0
    faster_option: str = ""
    notes: list[str] = field(default_factory=list)


def purchase_plan(
    data: PlanningData,
    result: MrpResult,
    *,
    offers: list[SupplierOffer],
    suppliers: dict[str, Supplier],
    deliveries: list[DeliveryRecord],
    prices: list[PriceRecord],
    policy: SupplierPolicy,
) -> list[PurchaseLine]:
    out: list[PurchaseLine] = []
    spare = surplus(result)  # stock left in other warehouses after their own demand: move it before buying
    for p in sorted(result.planned_orders, key=lambda p: (p.release or date.max, p.item_id)):
        if p.action != "buy":
            continue
        item = data.items.get(p.item_id)
        line = PurchaseLine(
            p.id,
            p.item_id,
            item.description if item else "",
            p.warehouse_id,
            p.quantity,
            p.need,
            p.release,
            bool(p.release and p.release < data.today),
            list(p.pegs),
        )
        pol = data.policy(p.item_id, p.warehouse_id)
        cmp = compare_suppliers(
            p.item_id,
            p.quantity,
            today=data.today,
            need_date=p.need,
            offers=offers,
            suppliers=suppliers,
            deliveries=deliveries,
            prices=prices,
            policy=policy,
            calendar=data.calendar,
            receiving_days=pol.receiving_days,
            inspection_days=pol.inspection_days,
        )
        eligible = [o for o in cmp.offers if o.eligible]
        line.eligible_suppliers = len(eligible)
        best = next((o for o in cmp.offers if o.eligible and o.rank == 1), None)
        if best is None:
            line.notes.append(
                cmp.gaps[0] if cmp.gaps else "No eligible supplier for this item: source one before ordering."
            )
        else:
            line.supplier_id, line.supplier_name = best.supplier_id, best.supplier_name
            line.unit_cost, line.total_cost, line.currency = best.effective_unit_cost, best.total_cost, best.currency
            line.earliest_delivery, line.meets_need_date = best.earliest_delivery, best.meets_need_date
            if best.meets_need_date is False:
                fast = next((o for o in eligible if o.meets_need_date), None)
                if fast is not None:
                    line.faster_option = (
                        f"{fast.supplier_name} delivers by {fast.earliest_delivery} (needed {p.need})"
                        + (
                            f" at {fast.effective_unit_cost} {fast.currency} per unit"
                            if fast.effective_unit_cost
                            else ""
                        )
                    )
                else:
                    line.notes.append(
                        "No eligible supplier can deliver by the need date: expedite or agree a later date."
                    )
            line.notes += [n for n in best.notes if "unknown" in n][:1]
        elsewhere = [(w, q) for (i, w), q in spare.items() if i == p.item_id and w != p.warehouse_id and q > 0]
        if elsewhere:
            w, q = max(elsewhere, key=lambda x: x[1])
            line.notes.append(
                f"{w} holds {q.normalize():f} spare: a transfer may cover this instead of buying "
                "(Orders & materials › Inventory balance)."
            )
        if line.release_overdue:
            line.notes.insert(0, f"Should have been ordered by {p.release}: order now or expect a late receipt.")
        out.append(line)
    return out


# ------------------------------------------------------------------------------------------------ lead times


@dataclass
class SupplierLead:
    supplier_id: str
    supplier_name: str
    lead_days: int | None
    approved: bool


@dataclass
class LeadTimeRow:
    item_id: str
    description: str
    warehouse_id: str | None
    procurement: str
    lead_days: int | None
    receiving_days: int
    inspection_days: int
    total_days: int | None
    suppliers: list[SupplierLead]
    fastest_supplier: str = ""
    fastest_days: int | None = None
    status: str = "ok"  # ok, missing, check
    note: str = ""


def lead_times(data: PlanningData, offers: list[SupplierOffer], suppliers: dict[str, Supplier]) -> list[LeadTimeRow]:
    by_item: dict[str, list[SupplierOffer]] = defaultdict(list)
    for o in offers:
        by_item[o.item_id].append(o)
    rows: list[LeadTimeRow] = []
    keys: set[tuple[str, str | None]] = {(p.item_id, p.warehouse_id) for p in data.policies}
    keys |= {(s.item_id, s.warehouse_id) for s in data.stock}
    keys |= {(d.item_id, d.warehouse_id) for d in data.demand}
    keys |= {(i, None) for i in by_item}
    seen_specific = {(i, w) for i, w in keys if w is not None}
    for item_id, wh in sorted(keys, key=lambda k: (k[0], k[1] or "")):
        item = data.items.get(item_id)
        if item is None or item.phantom:
            continue
        if wh is None and any(i == item_id for i, _ in seen_specific):
            continue  # a warehouse row already covers this item
        pol = data.policy(item_id, wh) if wh else next((p for p in data.policies if p.item_id == item_id), None)
        procurement = (pol.procurement if pol and pol.procurement else item.procurement) or "buy"
        lead = pol.lead_days if pol else None
        recv = pol.receiving_days if pol else 0
        insp = pol.inspection_days if pol else 0
        sup = [
            SupplierLead(
                o.supplier_id,
                suppliers[o.supplier_id].name if o.supplier_id in suppliers else o.supplier_id,
                o.lead_days,
                o.approved,
            )
            for o in sorted(
                by_item.get(item_id, []), key=lambda o: (o.lead_days is None, o.lead_days or 0, o.supplier_id)
            )
        ]
        approved = [s for s in sup if s.approved and s.lead_days is not None]
        row = LeadTimeRow(
            item_id,
            item.description,
            wh,
            procurement,
            lead,
            recv,
            insp,
            None if lead is None else lead + recv + insp,
            sup,
        )
        if approved:
            row.fastest_supplier, row.fastest_days = approved[0].supplier_name, approved[0].lead_days
        if lead is None:
            if procurement == "make":
                row.status, row.note = "missing", "No production lead time: orders for this item cannot be dated."
            elif approved:
                row.status, row.note = (
                    "check",
                    f"No planning lead time; the fastest approved quote is {approved[0].lead_days} working days.",
                )
            else:
                row.status, row.note = "missing", "No lead time and no supplier quote: purchases cannot be dated."
        elif procurement == "buy" and approved and approved[0].lead_days is not None and approved[0].lead_days < lead:
            row.status = "check"
            row.note = (
                f"Planning uses {lead} working days, but {approved[0].supplier_name} quotes {approved[0].lead_days}: "
                "ordering from that supplier could shorten the plan."
            )
        rows.append(row)
    return rows


# ------------------------------------------------------------------------------------------------ inventory balance


@dataclass
class BalanceRow:
    item_id: str
    description: str
    warehouse_id: str
    on_hand: Decimal
    safety_stock: Decimal
    shortage: Decimal  # projected net requirement still to be bought or made here
    first_need: date | None
    spare: Decimal  # usable stock left after this warehouse's own demand and safety stock
    status: str  # shortage, below_safety, surplus, balanced


@dataclass
class TransferSuggestion:
    item_id: str
    source: str
    destination: str
    quantity: Decimal
    reduces_purchase: bool
    note: str


def balance(data: PlanningData, result: MrpResult) -> tuple[list[BalanceRow], list[TransferSuggestion]]:
    usable: dict[tuple[str, str], Decimal] = defaultdict(lambda: ZERO)
    for s in data.stock:
        if s.usable_on(data.today):
            usable[(s.item_id, s.warehouse_id)] += s.quantity
    short: dict[tuple[str, str], Decimal] = defaultdict(lambda: ZERO)
    need: dict[tuple[str, str], date] = {}
    buy: dict[tuple[str, str], bool] = {}
    for p in result.planned_orders:
        k = (p.item_id, p.warehouse_id)
        short[k] += p.net
        need[k] = min(need.get(k, p.need), p.need)
        buy[k] = buy.get(k, False) or p.action == "buy"
    spare = surplus(result)
    rows: list[BalanceRow] = []
    for k in sorted(set(usable) | set(short) | set(spare)):
        item = data.items.get(k[0])
        if item is None or item.phantom:
            continue
        safety = data.policy(*k).safety_stock
        on_hand, sh, sp = usable.get(k, ZERO), short.get(k, ZERO), spare.get(k, ZERO)
        status = "shortage" if sh > 0 else "below_safety" if on_hand < safety else "surplus" if sp > 0 else "balanced"
        rows.append(BalanceRow(k[0], item.description, k[1], on_hand, safety, sh, need.get(k), sp, status))
    suggestions: list[TransferSuggestion] = []
    remaining = dict(spare)
    for r in rows:
        if r.shortage <= 0:
            continue
        left = r.shortage
        for (item_id, src), qty in sorted(remaining.items(), key=lambda kv: -kv[1]):
            if item_id != r.item_id or src == r.warehouse_id or qty <= 0 or left <= 0:
                continue
            move = min(qty, left)
            remaining[(item_id, src)] = qty - move
            left -= move
            suggestions.append(
                TransferSuggestion(
                    r.item_id,
                    src,
                    r.warehouse_id,
                    move,
                    buy.get((r.item_id, r.warehouse_id), False),
                    f"{src} holds {qty.normalize():f} spare after its own demand; moving {move.normalize():f} covers "
                    + ("all" if left <= 0 else "part")
                    + f" of the shortage at {r.warehouse_id} (needed {r.first_need}). Transfer time and cost are "
                    "not maintained: confirm them before choosing this over a purchase.",
                )
            )
    return rows, suggestions
