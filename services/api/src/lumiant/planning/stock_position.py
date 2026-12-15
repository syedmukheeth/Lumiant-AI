"""Stock position: physical, usable, allocated, free and available-to-promise stock per item and warehouse.

Definitions (docs/INVENTORY_ALLOCATION_AND_FREE_STOCK.md); every quantity is in the item's base unit:

- physical      every stock line, whatever its status.
- usable        unrestricted, company-owned, not expired. The rest is shown by reason (quality inspection, blocked,
                restricted, in transit, returns, expired, customer- or consignment-owned) and never counted as usable.
- allocated     open reservations. A reservation holds usable stock for exactly one purpose (a customer order, a
                production order, a transfer or another reference), so each is counted once — never a reservation
                *and* the demand it covers.
- free          usable − allocated. Negative means over-allocated and is reported as such, not clipped to zero.
- unreserved demand  open customer-order quantity not covered by a reservation for that order line, plus production
                component requirements (required − issued) not covered by a reservation for that order.
- incoming      open purchase orders and the remaining output of released production orders, on their due dates.
- available to promise (ATP)  what a *new* order can take without breaking an existing commitment: free stock plus
                incoming supply minus unreserved demand, cumulated by date; the ATP on a day is the lowest cumulative
                balance from that day on (stock needed by a later commitment is not offered now).

When the source does not provide reservations (or production orders), the dependent figures are None with the reason
in `gaps` — missing data is never treated as zero.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from lumiant.planning.model import ZERO, PlanningData, StockLine, Supply

OPEN_ORDER_STATUSES = frozenset({"RELEASED", "IN_PROGRESS", "STARTED", "PARTIALLY_CONFIRMED"})
CLOSED = frozenset({"CLOSED", "CANCELLED", "CANCELED", "COMPLETED", "DONE", "DELETED"})


@dataclass(frozen=True)
class Commitment:
    reservation_id: str
    item_id: str
    warehouse_id: str
    quantity: Decimal
    uom: str
    kind: str  # customer_order, production_order, transfer, other
    reference_id: str = ""
    reference_line: str = ""
    required_date: date | None = None


@dataclass(frozen=True)
class ProductionOrder:
    order_id: str
    item_id: str
    warehouse_id: str
    planned: Decimal
    completed: Decimal
    uom: str
    status: str
    due: date | None
    start: date | None = None
    customer_order_id: str = ""
    customer_order_line: str = ""

    @property
    def open(self) -> bool:
        return self.status.upper() not in CLOSED

    @property
    def remaining(self) -> Decimal:
        return max(self.planned - self.completed, ZERO)


@dataclass(frozen=True)
class ProductionComponent:
    order_id: str
    component_id: str
    warehouse_id: str
    required: Decimal
    issued: Decimal
    uom: str

    @property
    def remaining(self) -> Decimal:
        return max(self.required - self.issued, ZERO)


@dataclass
class ComponentUse:
    production_order: str
    status: str
    due: date | None
    required: Decimal
    issued: Decimal
    remaining: Decimal
    reserved: Decimal
    unreserved: Decimal


@dataclass
class AtpStep:
    day: date
    change: Decimal
    reason: str
    cumulative: Decimal


@dataclass
class Position:
    item_id: str
    description: str
    warehouse_id: str
    uom: str
    physical: Decimal = ZERO
    usable: Decimal = ZERO
    not_usable: dict[str, Decimal] = field(default_factory=dict)  # reason → quantity
    reserved_customer: Decimal | None = None
    reserved_production: Decimal | None = None
    reserved_other: Decimal | None = None
    allocated: Decimal | None = None
    free: Decimal | None = None
    over_allocated: Decimal = ZERO
    safety_stock: Decimal = ZERO
    incoming_purchase: Decimal = ZERO
    incoming_production: Decimal = ZERO
    unreserved_customer_demand: Decimal | None = None
    unreserved_production_demand: Decimal | None = None
    atp_now: Decimal | None = None
    atp_timeline: list[AtpStep] = field(default_factory=list)
    reservations: list[Commitment] = field(default_factory=list)
    production_use: list[ComponentUse] = field(default_factory=list)
    producing: list[ProductionOrder] = field(default_factory=list)
    excluded_lines: list[str] = field(default_factory=list)  # stock or commitments in another unit (never mixed)
    gaps: list[str] = field(default_factory=list)

    def earliest_for(self, quantity: Decimal) -> date | None:
        """First day on which a new order of `quantity` can be promised without breaking an existing commitment."""
        steps = self.atp_timeline
        for i, s in enumerate(steps):
            if min(x.cumulative for x in steps[i:]) >= quantity:
                return s.day
        return None


def _not_usable_reason(s: StockLine, today: date) -> str:
    if s.owner != "company":
        return f"{s.owner}-owned"
    if s.status in ("unrestricted", "available") and s.expiry is not None and s.expiry <= today:
        return "expired"
    return s.status


def stock_positions(
    data: PlanningData,
    *,
    commitments: list[Commitment] | None,
    production_orders: list[ProductionOrder] | None,
    components: list[ProductionComponent] | None,
    item_id: str | None = None,
    warehouse_id: str | None = None,
) -> list[Position]:
    """`commitments` / `production_orders` None = not provided by the source (gap), [] = provided and empty."""
    today = data.today

    def wanted(i: str, w: str) -> bool:
        return (item_id is None or i == item_id) and (warehouse_id is None or w == warehouse_id)

    def base_uom(i: str) -> str:
        item = data.items.get(i)
        return item.base_uom if item else ""

    pos: dict[tuple[str, str], Position] = {}

    def get(i: str, w: str) -> Position:
        if (i, w) not in pos:
            item = data.items.get(i)
            pos[(i, w)] = Position(i, item.description if item else "", w, base_uom(i))
        return pos[(i, w)]

    for s in data.stock:
        if not wanted(s.item_id, s.warehouse_id):
            continue
        p = get(s.item_id, s.warehouse_id)
        if s.uom and p.uom and s.uom != p.uom:
            p.excluded_lines.append(f"stock {s.quantity.normalize():f} {s.uom} ({s.status}) is not in {p.uom}")
            continue
        p.physical += s.quantity
        if s.usable_on(today):
            p.usable += s.quantity
        elif s.quantity > 0:
            reason = _not_usable_reason(s, today)
            p.not_usable[reason] = p.not_usable.get(reason, ZERO) + s.quantity

    for sp in data.supply:
        if wanted(sp.item_id, sp.warehouse_id) and sp.quantity > 0:
            p = get(sp.item_id, sp.warehouse_id)
            if sp.kind == "production":
                p.incoming_production += sp.quantity
            else:
                p.incoming_purchase += sp.quantity

    open_commitments = [c for c in commitments or [] if wanted(c.item_id, c.warehouse_id) and c.quantity > 0]
    for c in open_commitments:
        get(c.item_id, c.warehouse_id)
    orders = [o for o in production_orders or [] if o.open]
    for o in orders:
        if wanted(o.item_id, o.warehouse_id):
            get(o.item_id, o.warehouse_id).producing.append(o)
    open_ids = {o.order_id: o for o in orders}
    comps = [k for k in components or [] if k.order_id in open_ids and wanted(k.component_id, k.warehouse_id)]
    for k in comps:
        get(k.component_id, k.warehouse_id)

    # Customer demand per (item, warehouse) and order line; reservations covering it are subtracted line by line.
    demand_lines: dict[tuple[str, str], list[tuple[str, str, Decimal, date]]] = defaultdict(list)
    for d in data.demand:
        if d.kind == "customer_order" and wanted(d.item_id, d.warehouse_id):
            get(d.item_id, d.warehouse_id)
            demand_lines[(d.item_id, d.warehouse_id)].append((d.order_id, d.line, d.quantity, d.due))

    for (i, w), p in pos.items():
        p.safety_stock = data.policy(i, w).safety_stock
        mine = [c for c in open_commitments if (c.item_id, c.warehouse_id) == (i, w)]
        counted = []
        for c in mine:
            if c.uom and p.uom and c.uom != p.uom:
                p.excluded_lines.append(f"reservation {c.reservation_id} is in {c.uom}, not {p.uom}")
            else:
                counted.append(c)
        p.reservations = counted
        if commitments is None:
            p.gaps.append(
                "Reservation / allocation data is not provided by the source, so allocated and free stock cannot be "
                "calculated (connect stock reservations, e.g. SAP RESB or Odoo reserved stock moves)."
            )
        else:
            p.reserved_customer = sum((c.quantity for c in counted if c.kind == "customer_order"), ZERO)
            p.reserved_production = sum((c.quantity for c in counted if c.kind == "production_order"), ZERO)
            p.reserved_other = sum(
                (c.quantity for c in counted if c.kind not in ("customer_order", "production_order")), ZERO
            )
            p.allocated = p.reserved_customer + p.reserved_production + p.reserved_other
            p.free = p.usable - p.allocated
            p.over_allocated = max(p.allocated - p.usable, ZERO)

        # Unreserved demand: each order line or component line minus what is already reserved for it (no double count).
        if commitments is not None:
            cust = ZERO
            events: list[tuple[date, Decimal, str]] = []
            for order_id, line, qty, due in demand_lines.get((i, w), []):
                held = sum(
                    (
                        c.quantity
                        for c in counted
                        if c.kind == "customer_order" and c.reference_id == order_id and c.reference_line in ("", line)
                    ),
                    ZERO,
                )
                open_qty = max(qty - held, ZERO)
                if open_qty > 0:
                    cust += open_qty
                    events.append((due, -open_qty, f"customer order {order_id}/{line}"))
            p.unreserved_customer_demand = cust
            if production_orders is None:
                p.gaps.append("Production orders are not provided by the source, so production demand is not included.")
            else:
                prod = ZERO
                for k in comps:
                    if (k.component_id, k.warehouse_id) != (i, w):
                        continue
                    order = open_ids[k.order_id]
                    held = sum(
                        (r.quantity for r in counted if r.kind == "production_order" and r.reference_id == k.order_id),
                        ZERO,
                    )
                    unres = max(k.remaining - held, ZERO)
                    p.production_use.append(
                        ComponentUse(
                            k.order_id, order.status, order.due, k.required, k.issued, k.remaining, held, unres
                        )
                    )
                    if unres > 0 and order.status.upper() != "PLANNED":
                        prod += unres
                        events.append((order.due or today, -unres, f"production order {k.order_id}"))
                p.unreserved_production_demand = prod
            for sp in data.supply:
                if (sp.item_id, sp.warehouse_id) == (i, w) and sp.quantity > 0:
                    events.append((sp.due, sp.quantity, f"{_supply_label(sp)} {sp.reference}"))
            if p.free is not None:
                running = p.free
                steps = [AtpStep(today, p.free, "free stock today", p.free)]
                for day, change, reason in sorted(events, key=lambda e: (max(e[0], today), e[1])):
                    running += change
                    steps.append(AtpStep(max(day, today), change, reason, running))
                p.atp_timeline = steps
                p.atp_now = min(s.cumulative for s in steps)
    return sorted(pos.values(), key=lambda p: (p.item_id, p.warehouse_id))


def _supply_label(sp: Supply) -> str:
    return {"purchase": "purchase order", "production": "production order", "transfer": "transfer"}.get(
        sp.kind, sp.kind
    )
