# Inventory Allocation and Free Stock

_14 Dec 2026, Phase 1 of the enterprise brief._

| | |
|---|---|
| **Code** | `services/api/src/lumiant/planning/stock_position.py`, loader in `planning/loader.py` |
| **API** | `GET /api/planning/stock-position?item=&warehouse=` |
| **Assistant tool** | `free_stock` |
| **Tests** | `tests/integration/test_stock_position.py` |

## The question it answers

"This is the stock we have, this is the stock already allocated, and this is what remains for us."

## Definitions

Every quantity is in the item's base unit. Stock or reservations in another unit are listed as excluded, never mixed.

| Quantity | Definition | Kind |
|---|---|---|
| Physical | Every stock line, whatever its status | balance |
| Usable | Unrestricted, company-owned, not expired | subset of physical |
| Not usable, by reason | quality inspection, blocked, restricted, in transit, returns, expired, customer- or consignment-owned | subsets of physical, shown separately |
| Allocated | Sum of **open** reservations (closed or cancelled reservations hold nothing) | commitment on usable stock |
| … reserved for customers / production / other | Split of allocated by reservation type | parts of allocated |
| Free | Usable − allocated. Negative = over-allocated, reported as such and never clipped to zero | derived |
| Unreserved customer demand | Open customer-order quantity minus reservations made for that order line | future commitment |
| Unreserved production demand | Production component requirement (required − issued) minus reservations made for that production order; planned (unreleased) orders are listed but not counted | future commitment |
| Incoming | Open purchase orders and the remaining output (planned − completed) of released production orders, on their due dates | expected supply |
| Available to promise (ATP) | Free + incoming − unreserved demand, cumulated by date. The ATP on a day is the **lowest** cumulative balance from that day on, so stock that a later commitment needs is never offered to a new order | derived |

### Why nothing is counted twice

- **A reservation and the demand it covers are one requirement.**
  - A customer order of 60 with 30 already reserved adds 30 to allocated and 30 to unreserved demand, not 60 to each.
  - The same applies to production components.
- **Planning engine (MRP) treatment of each reservation type:**
  - **Production, transfer and other reservations** are deducted from usable stock before planning, because those commitments are not part of the planned demand.
  - **Customer-order reservations are not deducted.** Their order is already in the planned demand, so deducting them too would count it twice.
- **Make-to-order production:**
  - A production order that serves a customer order (`customer_order_id`) brings its remaining output as incoming supply of the finished item.
  - Its component requirements are demand on the components.
  - These are different items, so there is no overlap.

## Missing data

**Missing data is never zero.**

- **No reservation data from the source** (`stock_reservation` not mapped):
  - `allocated`, `free` and ATP are **None**;
  - the gap says why: "Reservation / allocation data is not provided by the source…";
  - the assistant says "allocated and free stock cannot be calculated" (failure type `missing_source_data`).
  - demo-alpha is in this situation.
- **No production orders** (`production_order` not mapped): production demand is left out, with a gap note.

## Canonical datasets

These are new in Phase 1 and are mapped per tenant in its YAML like every other dataset.

| Dataset | Key fields | Typical sources |
|---|---|---|
| `stock_reservation` | reservation_id, item_id, warehouse_id, quantity, uom, reservation_type (customer_order / production_order / transfer / other), reference_id, reference_line, required_date, status | SAP RESB; Odoo reserved `stock.move`; Oracle reservations |
| `production_order` | production_order_id, item_id, warehouse_id, planned_quantity, completed_quantity, uom, status, start_date, due_date, customer_order_id, customer_order_line | SAP AFKO/AFPO; Odoo `mrp.production` |
| `production_component` | production_order_id, component_id, warehouse_id, required_quantity, issued_quantity, uom | SAP RESB components; Odoo raw-material moves |

## Demo data (demo-delta)

All values are fictional:

- `PRD-5001` (released) makes 30 FG-VALVE-50 at RYD1 for SO-1003, and 20 are done.
- Its remaining components are reserved: casing 10, seal 6 of 10, and bolts 40.
- `RES-9001` holds 30 finished valves for SO-1003.
- `PRD-5002` (planned pump order) is listed but not counted as supply.
- `RES-8999` is closed and holds nothing.

Hand-worked results, which the tests assert:

| Item @ RYD1 | Physical | Usable | Allocated | Free | Notes |
|---|---|---|---|---|---|
| FG-VALVE-50 | 40 | 40 | 30 (SO-1003) | 10 | 10 incoming from PRD-5001; 30 unreserved SO-1003 demand; ATP 10 → 20 → −10, so **no** new order can be promised at Riyadh without breaking SO-1003, while Dammam (160 free) can |
| RM-CASING | 30 | 30 | 10 (PRD-5001) | 20 | 20 incoming on PO-OPEN-CAS |
| RM-SEAL | 38 | 30 (8 in an expired lot) | 6 (PRD-5001) | 24 | 4 seals still unreserved for PRD-5001 |

## Assistant

`free_stock` answers questions such as:

- "How much free stock of FG-VALVE-50?"
- "How much stock is allocated / committed?"
- "What remains for new orders?"
- "Which production orders are using RM-CASING?"
- "Can we take a new order of 5 without affecting existing commitments?" This is answered per warehouse, with the date.

With no item named, it lists positions and does not add up free stock, because units differ. "Which production orders are using this material?" without an item asks which item. Answers carry "Data as of <date>" and a staleness warning when the source is older than the tenant's limit.

## Open question for the owner

**"Free hoard stock"**, from the meeting notes, is not defined anywhere in the code, data or documentation. It could mean free stock as defined here, stock on hold, or stock kept back on purpose. It is recorded in `KNOWN_LIMITATIONS.md` and **not** implemented until the owner defines it.

## Not yet covered

- **Safety stock:** reported per position but not deducted from free or ATP. Making that deduction a tenant policy is a small follow-up once the owner confirms it.
- **MRP and customer reservations:** MRP does not yet force customer-reserved stock to its own order before other orders. Allocation follows order priority. The stock-position figures are exact; MRP's allocation is the planning view.
- **Dependent demand in ATP:** planned requirements from MRP for not-yet-released orders are shown in the Material plan, not in ATP.
