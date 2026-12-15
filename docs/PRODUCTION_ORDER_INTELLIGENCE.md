# Production Order Intelligence

_14 Dec 2026, Phase 1._ The canonical model, demo data and stock-position engine are described in `INVENTORY_ALLOCATION_AND_FREE_STOCK.md`; this page covers how production orders are used.

## What is modelled

- **`production_order`:**
  - the item produced, the warehouse, planned and completed quantity, status, start and due dates;
  - the customer order line it serves, for make-to-order production.
- **`production_component`:**
  - each component's required and issued quantity per order.

## How production orders are used

| Use | Rule |
|---|---|
| Incoming supply of the produced item | Released / in-progress orders: planned − completed, on the due date (MRP scheduled receipt and stock-position "incoming"). Planned (unreleased) orders are listed, not counted |
| Component demand | Required − issued per component, minus reservations made for that production order. Reserved part counts in *allocated*; the rest is *unreserved production demand* (released orders only) |
| MRP | Production-order reservations reduce usable stock before planning; released-order output is supply |
| Traceability | Customer order → production order (`customer_order_id`) → components (`production_component`) → reservations (`stock_reservation.reference_id`) → stock |

## Assistant

- **"Which production orders are using RM-CASING?"** The `free_stock` tool answers with a table showing each order: status, quantity still to issue, reserved, not yet reserved, and due date.
- **"Which production orders are using this material?"** With no item named, the assistant asks which item.

## Not yet covered

- Routings, work centres and capacity: completion dates assume the work centre is free.
- Actual consumption history per production order, beyond `issued_quantity`.
- Variance between planned and actual consumption.
