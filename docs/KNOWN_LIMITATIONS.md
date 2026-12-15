# Known Limitations

_14 Dec 2026._ Current, verified limitations, so that nothing is presented as complete when it is not. Details and history are in `docs/logs/ISSUES.md` and `docs/ENTERPRISE_PRODUCTION_AUDIT.md`.

## Needs an owner decision or definition

| Topic | Limitation | What is needed |
|---|---|---|
| "Free hoard stock" | Term from meeting notes; not defined in code, data or docs. Not implemented | Owner's business definition (free stock as defined in `INVENTORY_ALLOCATION_AND_FREE_STOCK.md`? stock on hold? stock kept back on purpose?) |
| Safety stock in free stock | Shown, not deducted from free or available-to-promise | Owner's policy choice (deduct or not) |
| Production AI model | Production runs the built-in rule matcher (`mode: rules`); the Claude/Gemini tool-calling path exists but is off | API key and approval of the cost, then evaluation against the test set |
| Public demo | lumiant-ai.vercel.app is public with demo sign-in and Vercel Deployment Protection off; synthetic data only | Owner decision before any customer data |
| Production deployment | Only the owner can merge to `main`, which deploys to Vercel | Owner review and merge of each PR |

## Not built yet

| Area | Limitation |
|---|---|
| Data sync | No initial-load or incremental-sync engine, checkpoints, monthly movement summaries or reconciliation jobs. Questions query the source live (60 s result cache) |
| ERP connectors | PostgreSQL verified (SQL connector). SQL Server, MySQL and Oracle compile and pass the SQL guard but are not tested against real engines. No SAP, Odoo-application or Oracle Fusion connector. SAP MB52/material-master file import works |
| Warehouse transfers | Transfer time and cost between warehouses are not modelled; transfer suggestions cover quantities only |
| Assistant failure types | Answers explain failures in words and carry `failure_type` for the stock-position tool only; no standard classification across all answers |
| Evaluation | About 270 routing/terminology checks plus 90+ planning scenarios; not yet 250 end-to-end questions with ground-truth numbers |
| MRP vs reservations | MRP does not force customer-reserved stock to its own order before other orders (allocation follows order priority) |
| Production capacity | Completion dates assume the work centre is free |
| Hardening | Rate limits not on every route; no tracing backend; no backup/restore drill or load test performed |
