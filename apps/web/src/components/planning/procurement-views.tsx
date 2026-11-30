"use client";

import { ArrowRight, Download, Search } from "lucide-react";
import { useMemo, useState } from "react";

import { DateCell, PlanningIssues, Qty, RecommendationNote, Stat } from "@/components/planning/shared";
import { ErrorState, Panel, Skeleton } from "@/components/data/widget";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Select } from "@/components/ui/field";
import { PageHeader } from "@/components/ui/page-header";
import { CodeName, DataTable, HeadRow, Td, Th, Tr } from "@/components/ui/table";
import type { BalanceRow, LeadTimeRow, PurchaseLine } from "@/lib/api";
import { formatCount, formatMoney, humanize } from "@/lib/format";
import { useBalance, useLeadTimes, usePurchasePlan } from "@/lib/hooks";
import { enterDelay } from "@/lib/motion";

function csvCell(v: unknown): string {
  let s = v === null || v === undefined ? "" : String(v);
  if (/^[=+\-@\t\r]/.test(s)) s = `'${s}`;
  return /[",\n\r]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
}

function downloadCsv(name: string, header: string[], rows: unknown[][]) {
  const text = [header, ...rows].map((r) => r.map(csvCell).join(",")).join("\r\n");
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([`﻿${text}`], { type: "text/csv;charset=utf-8" }));
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

// ------------------------------------------------------------------------------------------------ purchase plan

/** Procure › Purchase plan: what to buy for open orders, from whom, by when, at what cost. */
export function PurchasePlanPage() {
  const { data, error, isPending } = usePurchasePlan();
  const [wh, setWh] = useState("");
  const [only, setOnly] = useState<"all" | "overdue" | "no_supplier">("all");
  const [q, setQ] = useState("");
  const lines = useMemo(
    () =>
      (data?.lines ?? []).filter(
        (l) =>
          (!wh || l.warehouse_id === wh) &&
          (only === "all" || (only === "overdue" ? l.release_overdue : l.supplier_id === null)) &&
          (!q.trim() || `${l.item_id} ${l.description} ${l.supplier_name} ${l.for_orders.join(" ")}`.toLowerCase().includes(q.trim().toLowerCase())),
      ),
    [data, wh, only, q],
  );
  const warehouses = Array.from(new Set((data?.lines ?? []).map((l) => l.warehouse_id))).sort();
  return (
    <div className="mx-auto max-w-[96rem] space-y-5">
      <PageHeader
        title="Purchase plan"
        description="The raw materials and bought parts still missing for your open customer orders — net of stock, open purchase orders and approved alternates — each with the supplier that offers the best value in time, its cost and the orders it serves."
      />
      {isPending ? (
        <Skeleton className="h-96 w-full" />
      ) : error ? (
        <Panel title="Purchase plan"><ErrorState error={error} /></Panel>
      ) : (
        <>
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-4" style={enterDelay(1)}>
            <Stat label="Lines to buy" value={formatCount(data.summary.lines)} hint={`planned on ${data.today}`} />
            <Stat label="Should already be ordered" value={formatCount(data.summary.overdue)} tone={data.summary.overdue ? "signal" : undefined} hint="order date has passed" />
            <Stat label="No eligible supplier" value={formatCount(data.summary.without_supplier)} tone={data.summary.without_supplier ? "signal" : undefined} hint="source before ordering" />
            <Stat
              label="Estimated spend"
              value={Object.entries(data.summary.totals).map(([cur, v]) => formatMoney(v, cur, { compact: true })).join(" · ") || "—"}
              hint="recommended suppliers, known charges"
            />
          </div>
          <Panel
            title="What to buy"
            subtitle="Sorted by order-by date. The supplier is ranked on landed cost, quality, on-time record and lead time (balanced policy)."
            actions={
              <Button
                size="sm"
                variant="ghost"
                onClick={() =>
                  downloadCsv(
                    "purchase-plan.csv",
                    ["Item", "Description", "Warehouse", "Quantity", "Order by", "Needed", "Supplier", "Unit cost", "Total", "Currency", "Delivery", "For orders", "Notes"],
                    lines.map((l) => [l.item_id, l.description, l.warehouse_id, l.quantity, l.release, l.need, l.supplier_name, l.unit_cost, l.total_cost, l.currency, l.earliest_delivery, l.for_orders.join(" "), l.notes.join(" ")]),
                  )
                }
              >
                <Download size={13} aria-hidden /> CSV
              </Button>
            }
          >
            <div className="mb-3 flex flex-wrap items-end gap-2">
              <label className="relative">
                <span className="sr-only">Search</span>
                <Search size={13} className="pointer-events-none absolute top-1/2 left-2.5 -translate-y-1/2 text-ink-3" aria-hidden />
                <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Item, supplier or order" data-focus-frame className="h-8 w-52 rounded-control border border-line bg-surface pr-2 pl-7 text-xs text-ink outline-none placeholder:text-ink-3 focus:border-accent" />
              </label>
              <Select size="sm" value={wh} onChange={(e) => setWh(e.target.value)} aria-label="Warehouse">
                <option value="">All warehouses</option>
                {warehouses.map((w) => (
                  <option key={w} value={w}>{w}</option>
                ))}
              </Select>
              <Select size="sm" value={only} onChange={(e) => setOnly(e.target.value as typeof only)} aria-label="Show">
                <option value="all">All lines</option>
                <option value="overdue">Only overdue</option>
                <option value="no_supplier">Only without supplier</option>
              </Select>
              <span className="text-xs text-ink-3">{formatCount(lines.length)} of {formatCount(data.lines.length)} lines</span>
            </div>
            <DataTable minWidth="70rem" testId="purchase-plan">
              <thead>
                <HeadRow>
                  <Th>Item</Th>
                  <Th>Warehouse</Th>
                  <Th align="right">Quantity</Th>
                  <Th>Order by</Th>
                  <Th>Needed</Th>
                  <Th>Recommended supplier</Th>
                  <Th align="right">Cost</Th>
                  <Th>Delivery</Th>
                  <Th>For orders</Th>
                </HeadRow>
              </thead>
              <tbody>
                {lines.map((l: PurchaseLine) => (
                  <Tr key={l.planned_order}>
                    <Td>
                      <CodeName code={l.item_id} name={l.description} />
                      {l.notes.map((n) => (
                        <span key={n} className="mt-0.5 block max-w-72 text-xs text-signal">{n}</span>
                      ))}
                    </Td>
                    <Td><span className="code text-xs">{l.warehouse_id}</span></Td>
                    <Td align="right"><Qty value={l.quantity} /></Td>
                    <Td><DateCell value={l.release} late={l.release_overdue} /></Td>
                    <Td><DateCell value={l.need} /></Td>
                    <Td>
                      {l.supplier_id ? (
                        <>
                          <span className="text-sm text-ink">{l.supplier_name}</span>
                          <span className="block text-xs text-ink-3">{l.eligible_suppliers} eligible supplier{l.eligible_suppliers === 1 ? "" : "s"} compared</span>
                          {l.faster_option && <span className="block max-w-64 text-xs text-accent">Faster: {l.faster_option}</span>}
                        </>
                      ) : (
                        <Badge tone="signal">No eligible supplier</Badge>
                      )}
                    </Td>
                    <Td align="right">
                      {l.total_cost ? (
                        <>
                          <span className="figure">{formatMoney(l.total_cost, l.currency)}</span>
                          {l.unit_cost && <span className="block text-xs text-ink-3">{formatMoney(l.unit_cost, l.currency)} / unit</span>}
                        </>
                      ) : (
                        <span className="text-ink-3">—</span>
                      )}
                    </Td>
                    <Td>
                      <DateCell value={l.earliest_delivery} late={l.meets_need_date === false} />
                      {l.meets_need_date !== null && <span className={`block text-xs ${l.meets_need_date ? "text-ok" : "text-signal"}`}>{l.meets_need_date ? "in time" : "after need date"}</span>}
                    </Td>
                    <Td><span className="code text-xs">{l.for_orders.join(", ") || "—"}</span></Td>
                  </Tr>
                ))}
              </tbody>
            </DataTable>
            <div className="mt-3 space-y-2">
              <PlanningIssues issues={data.issues} />
              <RecommendationNote>Recommendation for a buyer to review and approve — no purchase order is created. Open Supplier comparison for the full evidence on any item.</RecommendationNote>
            </div>
          </Panel>
        </>
      )}
    </div>
  );
}

// ------------------------------------------------------------------------------------------------ inventory balance

const BAL: Record<BalanceRow["status"], { label: string; tone: "signal" | "accent" | "ok" | "neutral" }> = {
  shortage: { label: "Shortage", tone: "signal" },
  below_safety: { label: "Below safety stock", tone: "signal" },
  surplus: { label: "Spare stock", tone: "accent" },
  balanced: { label: "Balanced", tone: "ok" },
};

/** Orders & materials › Inventory balance. */
export function BalanceView() {
  const { data, error, isPending } = useBalance();
  const [status, setStatus] = useState("");
  if (isPending) return <Skeleton className="h-72 w-full" />;
  if (error) return <Panel title="Inventory balance"><ErrorState error={error} /></Panel>;
  const rows = data.rows.filter((r) => !status || r.status === status);
  return (
    <div className="space-y-5">
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Stat label="Shortages ahead" value={formatCount(data.summary.shortage ?? 0)} tone={data.summary.shortage ? "signal" : undefined} hint="item–warehouses short of demand" />
        <Stat label="Below safety stock" value={formatCount(data.summary.below_safety ?? 0)} tone={data.summary.below_safety ? "signal" : undefined} />
        <Stat label="Spare stock" value={formatCount(data.summary.surplus ?? 0)} hint="left after own demand and safety stock" />
        <Stat label="Balanced" value={formatCount(data.summary.balanced ?? 0)} tone="ok" />
      </div>
      {data.transfers.length > 0 && (
        <Panel title="Rebalance before buying" subtitle="Spare stock in one warehouse that covers a shortage in another.">
          <ul className="space-y-2" data-testid="balance-transfers">
            {data.transfers.map((t) => (
              <li key={`${t.item_id}-${t.source}-${t.destination}`} className="rounded-control border border-accent/30 bg-accent-soft/40 p-3 text-sm">
                <p className="flex flex-wrap items-center gap-2 font-medium text-ink">
                  <span className="code">{t.item_id}</span>
                  <span className="code text-xs">{t.source}</span>
                  <ArrowRight size={13} aria-hidden />
                  <span className="code text-xs">{t.destination}</span>
                  <Qty value={t.quantity} />
                  {t.reduces_purchase && <Badge tone="ok">avoids a purchase</Badge>}
                </p>
                <p className="mt-1 text-xs text-ink-2">{t.note}</p>
              </li>
            ))}
          </ul>
        </Panel>
      )}
      <Panel
        title="Stock position by warehouse"
        subtitle="Usable stock against safety stock, the projected shortage still to buy or make, and spare stock after this warehouse's own demand."
        actions={
          <Select size="sm" value={status} onChange={(e) => setStatus(e.target.value)} aria-label="Status">
            <option value="">All statuses</option>
            {Object.entries(BAL).map(([k, v]) => (
              <option key={k} value={k}>{v.label}</option>
            ))}
          </Select>
        }
      >
        <DataTable minWidth="56rem" testId="balance-table">
          <thead>
            <HeadRow>
              <Th>Item</Th>
              <Th>Warehouse</Th>
              <Th align="right">Usable stock</Th>
              <Th align="right">Safety stock</Th>
              <Th align="right">Shortage</Th>
              <Th>First need</Th>
              <Th align="right">Spare</Th>
              <Th>Status</Th>
            </HeadRow>
          </thead>
          <tbody>
            {rows.map((r) => (
              <Tr key={`${r.item_id}-${r.warehouse_id}`}>
                <Td><CodeName code={r.item_id} name={r.description} /></Td>
                <Td><span className="code text-xs">{r.warehouse_id}</span></Td>
                <Td align="right"><Qty value={r.on_hand} /></Td>
                <Td align="right"><Qty value={r.safety_stock} /></Td>
                <Td align="right">{r.shortage === "0" ? <span className="text-ink-3">—</span> : <span className="figure text-signal"><Qty value={r.shortage} /></span>}</Td>
                <Td>{r.first_need ? <DateCell value={r.first_need} /> : <span className="text-ink-3">—</span>}</Td>
                <Td align="right">{r.spare === "0" ? <span className="text-ink-3">—</span> : <Qty value={r.spare} />}</Td>
                <Td><Badge tone={BAL[r.status].tone}>{BAL[r.status].label}</Badge></Td>
              </Tr>
            ))}
          </tbody>
        </DataTable>
        <div className="mt-3"><RecommendationNote>Planning result: no transfer or order is created. Obsolete and slow-moving stock is reviewed under Item master › Lifecycle review.</RecommendationNote></div>
      </Panel>
    </div>
  );
}

// ------------------------------------------------------------------------------------------------ lead times

const LT: Record<LeadTimeRow["status"], { label: string; tone: "signal" | "accent" | "ok" }> = {
  missing: { label: "Missing", tone: "signal" },
  check: { label: "Check", tone: "accent" },
  ok: { label: "OK", tone: "ok" },
};

/** Item master › Lead times. */
export function LeadTimesView() {
  const { data, error, isPending } = useLeadTimes();
  const [only, setOnly] = useState("");
  if (isPending) return <Skeleton className="h-72 w-full" />;
  if (error) return <Panel title="Lead times"><ErrorState error={error} /></Panel>;
  const rows = data.rows.filter((r) => !only || r.status === only);
  return (
    <Panel
      title="Lead time per item"
      subtitle={`${formatCount(data.summary.items)} items · ${formatCount(data.summary.missing)} missing · ${formatCount(data.summary.check)} to check. Planning uses production lead time (make) or delivery time (buy) plus receiving and inspection, in working days.`}
      actions={
        <Select size="sm" value={only} onChange={(e) => setOnly(e.target.value)} aria-label="Status">
          <option value="">All items</option>
          <option value="missing">Missing</option>
          <option value="check">To check</option>
          <option value="ok">OK</option>
        </Select>
      }
    >
      <DataTable minWidth="66rem" testId="lead-times">
        <thead>
          <HeadRow>
            <Th>Item</Th>
            <Th>Warehouse</Th>
            <Th>Make / buy</Th>
            <Th align="right">Lead time</Th>
            <Th align="right">Receiving + inspection</Th>
            <Th align="right">Total</Th>
            <Th>Supplier quotes</Th>
            <Th>Status</Th>
          </HeadRow>
        </thead>
        <tbody>
          {rows.map((r) => (
            <Tr key={`${r.item_id}-${r.warehouse_id ?? "*"}`}>
              <Td><CodeName code={r.item_id} name={r.description} /></Td>
              <Td><span className="code text-xs">{r.warehouse_id ?? "all"}</span></Td>
              <Td><span className="text-xs">{humanize(r.procurement)}</span></Td>
              <Td align="right">{r.lead_days === null ? <span className="text-signal">not maintained</span> : <span className="figure">{r.lead_days} d</span>}</Td>
              <Td align="right"><span className="figure">{r.receiving_days + r.inspection_days} d</span></Td>
              <Td align="right">{r.total_days === null ? <span className="text-ink-3">—</span> : <span className="figure">{r.total_days} d</span>}</Td>
              <Td>
                {r.suppliers.length === 0 ? (
                  <span className="text-xs text-ink-3">none</span>
                ) : (
                  <ul className="space-y-0.5 text-xs">
                    {r.suppliers.slice(0, 4).map((s) => (
                      <li key={s.supplier_id} className={s.approved ? "text-ink-2" : "text-ink-3 line-through"} title={s.approved ? undefined : "not approved"}>
                        {s.supplier_name}: <span className="figure">{s.lead_days ?? "?"} d</span>
                      </li>
                    ))}
                  </ul>
                )}
              </Td>
              <Td>
                <Badge tone={LT[r.status].tone}>{LT[r.status].label}</Badge>
                {r.note && <span className="mt-0.5 block max-w-64 text-xs text-ink-3">{r.note}</span>}
              </Td>
            </Tr>
          ))}
        </tbody>
      </DataTable>
    </Panel>
  );
}
