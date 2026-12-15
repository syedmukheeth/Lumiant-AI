# Enterprise Production Audit

_6 Dec 2026, branch `fix/reorder-semantics-and-enterprise-audit` from `main` at `d6f3c21` (PR #15 merged 30 Nov 2026)._ This is the Phase 0 audit requested in the owner's master execution brief. Every statement was checked against the code, the tests or production during this audit; historical claims were not taken on trust. Status words: **Works** (implemented and tested), **Partial**, **Missing**, **Unsafe**.

## 1. Headline findings

1. **The reorder-level answer was wrong on production, and the router caused it, not the data.**
   - Reproduced on `lumiant-ai.vercel.app`: "How many stock items are nearing their reorder levels?" ran `below_reorder`.
   - Any question containing "reorder" was routed there, and "nearing" had no meaning anywhere in the code.
   - The 80 was a real full count (a `COUNT(*)` over every matching pair), not invented. But the answer gave no distinct-item count and did not say that the table shows only 15 of the 80.
   - **Fixed on this branch** (section 3).
2. **Production runs the built-in rule matcher, not an AI model.**
   - `mode: rules` on production. `LUMIANT_AGENT_PROVIDER` is unset, which is the default and keeps cost at zero.
   - The Claude/Gemini tool-calling path exists, with numeric grounding and fake-client tests, but is switched off.
   - So "understand any wording" is limited today to the patterns and terminology the matcher knows. This is the single biggest gap against objective 1 of the brief (section 4).
3. **Free, allocated and reserved stock cannot be computed from a company's data yet.**
   - `stock_balance` distinguishes stock status: unrestricted, quality inspection, in transit, restricted, blocked, returns.
   - The canonical model has **no reservation or allocation dataset** and **no production orders**. Reservations exist only in planning test scenarios.
   - Customer orders are demand lines with no link to allocations.
4. **There is no data synchronisation layer.**
   - Every question queries the source (DuckDB, or the SQL connector) live, through a 60-second in-memory result cache per instance.
   - There is no initial load, checkpoint, incremental change capture, monthly summary table or reconciliation job.
   - Freshness is reported from the source's `data_as_of` with a stale flag (36 h), which is honest but not a sync status.
5. **ERP connectivity.**
   - The SQL connector (PostgreSQL verified in CI; SQL Server, MySQL and Oracle compile but are unverified) and SAP MB52/material-master file import are real.
   - There is no live SAP, Odoo or Oracle Fusion connector.
6. **The public demo is open.**
   - `lumiant-ai.vercel.app` uses demo sign-in on synthetic data, and Deployment Protection is off.
   - Acceptable only while the data stays synthetic. This is an owner decision, and nothing was changed.

## 2. Capability audit

| Area (brief part) | Status | Evidence / what is missing |
|---|---|---|
| Inventory intelligence: stock, value, ABC, risks (P1) | Works | `analyses/*`, metrics registry; API suite |
| Order fulfilment, multi-level BOM, MRP, alternates (P1, P7) | Works on canonical planning data | scenario harness (S01–S45); alternates only from approved `item_alternate` rules (never by similar description) |
| Purchase plan, supplier ranking, commitment protection, trends (P9) | Works (recommendation only) | `planning/procurement_plan.py`, `suppliers.py`, `commitment.py`; no PO is ever created |
| Duplicates, lifecycle, balance, lead times | Works | PR #15 tests |
| Physical vs usable stock (P6) | Partial | stock status exists; usable = unrestricted |
| Allocated / reserved / free stock, ATP (P6, P8) | **Works (Phase 1, 14 Dec)** | `stock_reservation`, `production_order`, `production_component` datasets; `planning/stock_position.py`; `free_stock` tool; missing reservation data reported as unknown, never zero (`INVENTORY_ALLOCATION_AND_FREE_STOCK.md`). "Free hoard stock" is still undefined and needs the owner's definition |
| Production orders, CO → PO → BOM traceability (P8) | **Works (Phase 1)** | released output is supply; component demand and reservations per order; `PRODUCTION_ORDER_INTELLIGENCE.md`. Capacity and routings still missing |
| Replenishment with MOQ, lot sizes, lead times, safety stock (P9) | Works for planned buy orders | MRP lot sizing plus supplier MOQ and effective cost; reorder-point replenishment (non-MRP items) is not unified with it |
| Human approval and draft-PO audit record (P9.4) | Partial | everything is recommendation-only and audited as reads; no draft or approval workflow object |
| Natural-language understanding (P11, P12) | Partial | rule matcher plus ERP/Arabic terminology layer; LLM path off; clarifications exist for items, orders and now reorder proximity |
| Shared pipeline for suggestions and free text (P14) | Works | suggestions are plain questions through the same `AgentService.chat` |
| Failure explanations (P13) | Partial | `unsupported` / `clarify` / 409 "needs data" answers say why; no formal failure taxonomy in the answer payload |
| Evaluation set (P15) | Partial | golden 53, adversarial 16, live 42, terminology 104, retrieval 45, planning harness 90+; not yet 250 end-to-end with ground-truth numbers |
| Data access: SQL connector, secret store, connection probe (P2-C) | Works (PostgreSQL) | read-only check and refusal of write-capable accounts; Fernet-encrypted saved URL |
| Initial load, incremental sync, checkpoints, monthly summaries (P3, P4.2) | **Missing** | see section 1 |
| Tenant isolation, RBAC, warehouse scope, cost gating (P17) | Works | security-tagged tests; scope injected server-side; the LLM never writes SQL (ADR-0002) |
| Prompt-injection posture (P17) | Works for the built-in path | labels never become filter values; grounding withholds untraced numbers |
| Rate limits (P17) | Partial | chat, query, export, login, planning; not every route |
| Observability (P18) | Partial | structured logs, request ids, audit; no tracing or metrics backend |
| Backup and restore drill, load test (P18) | Missing | documented only |

## 3. Fixed in this increment: reorder semantics (release-blocking, P10)

- **`near` mode in the reorder analysis:** on hand ≥ reorder level and ≤ level × (1 + p%), ordered by coverage. Below-reorder and excess behaviour is unchanged for every existing caller (Overview, Risks, reports, insights, levers).
- **Explicit proximity rule:** `policies.reorder_near_pct` per tenant. demo-alpha and demo-delta set 20%; demo-beta has none.
- **Resolution order:** a % stated in the question, then the tenant rule, then a **clarifying question** with choices ("within 10%", "within 20%", "already below"). "Nearing" is never silently answered as "below".
- **Assistant tool `near_reorder`:**
  - states the rule used;
  - reports pairs **and** distinct items;
  - says "shows N closest, out of T" when truncated;
  - lists the already-below count separately.
- **`below_reorder` answers** also report distinct items and truncation now.
- **Tests:** `tests/integration/test_reorder_semantics.py` (10).
  - The exact screenshot question is checked against an **independent Python recomputation** from raw policy and stock rows.
  - Also covered: the clarification path and its choices, a user-stated %, the below answer, five other wordings, and warehouse scope.

## 4. What must change, by phase (proposed)

| Phase | Scope | Why first |
|---|---|---|
| 1 | **Allocation data model:** canonical `stock_reservation` (item, warehouse, quantity, reference type: customer order / production order / other, status) and `production_order` (+ components); a stock-position service returning physical, usable, blocked, QI, reserved, free and incoming, with non-overlap rules; ATP | Objectives 6 and 8; needed before "free stock" or allocation answers can be truthful |
| 2 | **Sync layer:** initial load plus incremental sync per dataset (watermark / CDC / delta token) into a canonical store; checkpoint after commit; monthly movement summary with opening + net = closing reconciliation; sync-status API and UI | Objective 4 and large-database performance; the shape depends on the first customer's source (Q-001) |
| 3 | **Assistant:** enable and evaluate the LLM path on synthetic tenants (needs an API key and the owner's cost approval); failure taxonomy in answers; 250-utterance ground-truth evaluation | Objective 1; measured before switching |
| 4 | **Connectors:** verify SQL Server and Oracle on real engines; SAP via the customer's warehouse or released CDS views first | Needs customer environments |
| 5 | **Hardening:** remaining rate limits, tracing, backup drill, load test, Deployment Protection decision | Production readiness |

Each phase is a separate, tested PR. Nothing in phases 2–4 can be called complete without a real or sandbox source.

## 5. Baseline and verification (this audit)

- **Full API suite on this branch:** 1150 passed, 15 skipped (Redis/PostgreSQL-gated); ruff, format and mypy clean (TEST_RUNS S13-3). A latent test-helper flaw found on the way was fixed (ISSUES #78). One earlier run overlapped with code edits and is not counted.
- **Production reproduction:** `POST /api/agent/chat` as `alpha.admin` on `lumiant-ai.vercel.app` returned `mode: rules`, `tool_calls: [below_reorder]` for the screenshot question (6 Dec 2026).

## 6. Update 14 Dec 2026: Phase 1 delivered (branch `feature/stock-position-free-stock`)

**Stock position: physical, usable, allocated, free and available-to-promise.**
- Three new canonical datasets, loader support and the `stock_positions` engine.
- API `GET /api/planning/stock-position`, and the assistant tool `free_stock`.

**MRP now uses the commitments.**
- Production, transfer and other reservations reduce usable stock.
- Customer-order reservations are not deducted twice.
- Released production-order output counts as supply.

**Evidence.**
- `tests/integration/test_stock_position.py` (15) uses hand-worked values.
- Existing planning tests are unchanged.
- The demo data was adjusted so the plant-level "make" scenario still exists.

**Production deployment is blocked on the owner.**
- Only he can merge to `main`, which Vercel deploys.
- The Vercel account on this machine has no access to the `lumiant-ai` project.
