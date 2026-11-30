"use client";

import { ArrowDownRight, ArrowRight, ArrowUpRight, Table2, TrendingUp } from "lucide-react";
import { useMemo, useState } from "react";
import { CartesianGrid, ComposedChart, Line, ResponsiveContainer, Scatter, Tooltip, XAxis, YAxis } from "recharts";

import { ErrorState, Panel, Skeleton } from "@/components/data/widget";
import { Button } from "@/components/ui/button";
import { DataTable, HeadRow, Td, Th, Tr } from "@/components/ui/table";
import type { SupplierTrend, TrendLine } from "@/lib/api";
import { formatMoney, formatNumber } from "@/lib/format";
import { useSupplierTrends } from "@/lib/hooks";

type Measure = "price" | "rejection";
type Dot = { t: number; y: number; day: string; label: string; exact: string; ref: string; late: number | null };

/** Categorical slot by supplier id (fixed order, never cycled; validated against both surfaces). */
const color = (slot: number) => `var(--viz-${(slot % 8) + 1})`;
const ts = (d: string) => Date.parse(`${d}T00:00:00Z`);
const monthTick = (t: number) => new Date(t).toLocaleDateString(undefined, { month: "short", year: "2-digit", timeZone: "UTC" });
const shortName = (s: SupplierTrend) => s.supplier_name.replace(/\s*\(fictional\)\s*/i, "").split(" ")[0];

function Direction({ trend, good }: { trend: TrendLine | null; good: "falling" | "rising" }) {
  if (!trend) return <span className="text-xs text-ink-3">not enough history</span>;
  const Icon = trend.direction === "rising" ? ArrowUpRight : trend.direction === "falling" ? ArrowDownRight : ArrowRight;
  const tone = trend.direction === "flat" ? "text-ink-2" : trend.direction === good ? "text-ok" : "text-signal";
  return (
    <span className={`inline-flex items-center gap-0.5 text-xs font-medium ${tone}`}>
      <Icon size={13} aria-hidden />
      {trend.direction}
    </span>
  );
}

function TrendTooltip({ active, payload, measure, currency }: { active?: boolean; payload?: ReadonlyArray<{ payload?: unknown }>; measure: Measure; currency: string }) {
  const dot = payload?.map((p) => p.payload as Dot | undefined).find((p) => p && "ref" in p);
  if (!active || !dot) return null;
  return (
    <div className="rounded-control border border-line-strong bg-surface-3 px-3 py-2 text-xs shadow-[var(--elev-2)]">
      <p className="font-medium text-ink">{dot.label}</p>
      <p className="text-ink-3">{dot.day}{dot.ref ? ` · ${dot.ref}` : ""}</p>
      <p className="figure mt-1 text-ink">{measure === "price" ? formatMoney(dot.exact, currency) : `${dot.exact}% rejected`}</p>
      {dot.late !== null && dot.late > 0 && <p className="text-signal">{dot.late} days late</p>}
    </div>
  );
}

function TrendChart({ suppliers, measure, currency }: { suppliers: SupplierTrend[]; measure: Measure; currency: string }) {
  const series = useMemo(
    () =>
      suppliers.map((s) => {
        const dots: Dot[] = s.points
          .map((p) => ({ p, v: measure === "price" ? p.unit_price : p.rejection_pct }))
          .filter((x): x is { p: typeof x.p; v: string } => x.v !== null)
          .map(({ p, v }) => ({ t: ts(p.day), y: Number(v), day: p.day, label: s.supplier_name, exact: v, ref: p.reference, late: p.days_late }));
        const tr = measure === "price" ? s.price_trend : s.rejection_trend;
        const line = tr
          ? [
              { t: ts(tr.start_date), y: Number(tr.start_value) },
              { t: ts(tr.end_date), y: Number(tr.end_value), end: shortName(s) },
            ]
          : [];
        return { s, dots, line, dy: 0 };
      }),
    [suppliers, measure],
  );
  // End labels that would sit on top of each other (e.g. two suppliers at 0 %) are stacked 12 px apart, upwards (clear of the axis).
  const labelled = useMemo(() => {
    const ends = series.filter((x) => x.line.length).map((x) => x.line[1].y);
    const span = Math.max(1, Math.max(...ends, 0) - Math.min(...ends, 0));
    const placed: number[] = [];
    return series.map((x) => {
      if (!x.line.length) return x;
      const y = x.line[1].y;
      const clash = placed.filter((v) => Math.abs(v - y) < span * 0.06).length;
      placed.push(y);
      return { ...x, dy: clash * -12 };
    });
  }, [series]);
  const fmt = (v: number) => (measure === "price" ? `${currency} ${formatNumber(v, { maxFraction: 0 })}` : `${formatNumber(v, { maxFraction: 0 })}%`);
  return (
    <div className="figure h-64 text-caption" data-testid={`trend-chart-${measure}`}>
      <ResponsiveContainer width="100%" height="100%">
        <ComposedChart margin={{ top: 8, right: 56, bottom: 0, left: 0 }}>
          <CartesianGrid vertical={false} stroke="var(--viz-grid)" />
          <XAxis
            type="number"
            dataKey="t"
            domain={["dataMin", "dataMax"]}
            scale="time"
            tickFormatter={monthTick}
            tick={{ fill: "var(--ink-3)" }}
            tickLine={false}
            axisLine={false}
            minTickGap={32}
          />
          <YAxis
            type="number"
            dataKey="y"
            domain={measure === "price" ? ["auto", "auto"] : [0, "auto"]}
            tickFormatter={fmt}
            tick={{ fill: "var(--ink-3)" }}
            tickLine={false}
            axisLine={false}
            width={72}
            tickCount={5}
          />
          <Tooltip cursor={{ stroke: "var(--line-strong)", strokeDasharray: "3 3" }} content={(p) => <TrendTooltip {...p} measure={measure} currency={currency} />} />
          {series.map(({ s, dots }) => (
            // Actual deliveries: 2 px line through 8 px markers with a 2 px surface ring. Animation off (ISSUES #10).
            <Scatter
              key={`pts-${s.supplier_id}`}
              name={s.supplier_name}
              data={dots}
              fill={color(s.slot)}
              line={{ stroke: color(s.slot), strokeWidth: 2, strokeOpacity: 0.45 }}
              shape={(props: { cx?: number; cy?: number }) => (
                <circle cx={props.cx} cy={props.cy} r={4} fill={color(s.slot)} stroke="var(--surface)" strokeWidth={2} />
              )}
              isAnimationActive={false}
            />
          ))}
          {labelled.map(({ s, line, dy }) =>
            line.length ? (
              // Fitted trendline: dashed, same hue, direct-labelled at its end (identity never by colour alone).
              <Line
                key={`trend-${s.supplier_id}`}
                data={line}
                dataKey="y"
                stroke={color(s.slot)}
                strokeWidth={2}
                strokeDasharray="6 4"
                dot={false}
                activeDot={false}
                isAnimationActive={false}
                legendType="none"
                label={(props: { x?: number | string; y?: number | string; index?: number }) =>
                  props.index === 1 ? (
                    <text x={Number(props.x) + 6} y={Number(props.y) + dy} dy="0.35em" fill="var(--ink-2)" fontSize={11} fontFamily="var(--font-sans)">
                      {shortName(s)}
                    </text>
                  ) : (
                    <g />
                  )
                }
              />
            ) : null,
          )}
        </ComposedChart>
      </ResponsiveContainer>
    </div>
  );
}

function Legend({ suppliers, currency }: { suppliers: SupplierTrend[]; currency: string }) {
  return (
    <ul className="grid gap-2 sm:grid-cols-2 xl:grid-cols-4" aria-label="Suppliers">
      {suppliers.map((s) => (
        <li key={s.supplier_id} className="flex items-start gap-2 rounded-control border border-line px-3 py-2" data-testid={`trend-${s.supplier_id}`}>
          <span className="mt-1 h-2.5 w-2.5 shrink-0 rounded-full" style={{ background: color(s.slot) }} aria-hidden />
          <div className="min-w-0 text-xs">
            <p className="truncate font-medium text-ink">{s.supplier_name}</p>
            <p className="mt-0.5 flex flex-wrap items-center gap-x-1.5 text-ink-3">
              Price <Direction trend={s.price_trend} good="falling" />
              {s.price_trend?.change_pct && <span className="figure text-ink-2">{Number(s.price_trend.change_pct) > 0 ? "+" : ""}{s.price_trend.change_pct}%</span>}
            </p>
            <p className="flex flex-wrap items-center gap-x-1.5 text-ink-3">
              Rejections <Direction trend={s.rejection_trend} good="falling" />
              {s.on_time_pct !== null && <span>· on time <span className="figure text-ink-2">{formatNumber(s.on_time_pct, { maxFraction: 1 })}%</span></span>}
            </p>
            {s.price_trend && (
              <p className="text-ink-3">
                fitted {formatMoney(s.price_trend.start_value, currency)} → {formatMoney(s.price_trend.end_value, currency)}
              </p>
            )}
          </div>
        </li>
      ))}
    </ul>
  );
}

function TrendTable({ suppliers, currency }: { suppliers: SupplierTrend[]; currency: string }) {
  const rows = suppliers.flatMap((s) => s.points.map((p) => ({ s, p }))).sort((a, b) => a.p.day.localeCompare(b.p.day));
  return (
    <DataTable minWidth="40rem">
      <thead>
        <HeadRow>
          <Th>Received</Th>
          <Th>Supplier</Th>
          <Th align="right">Unit price</Th>
          <Th align="right">Rejected</Th>
          <Th align="right">Days late</Th>
        </HeadRow>
      </thead>
      <tbody>
        {rows.map(({ s, p }) => (
          <Tr key={`${s.supplier_id}-${p.day}-${p.reference}`}>
            <Td><span className="figure text-xs">{p.day}</span></Td>
            <Td><span className="text-xs">{s.supplier_name}</span></Td>
            <Td align="right">{p.unit_price ? <span className="figure">{formatMoney(p.unit_price, currency)}</span> : <span className="text-ink-3">—</span>}</Td>
            <Td align="right">{p.rejection_pct !== null ? <span className="figure">{p.rejection_pct}%</span> : <span className="text-ink-3">—</span>}</Td>
            <Td align="right"><span className={p.days_late && p.days_late > 0 ? "figure text-signal" : "figure"}>{p.days_late ?? "—"}</span></Td>
          </Tr>
        ))}
      </tbody>
    </DataTable>
  );
}

/** Price and quality over time for one item, every supplier on one scale, with dashed least-squares trendlines. */
export function SupplierTrends({ item }: { item: string }) {
  const { data, error, isPending } = useSupplierTrends(item);
  const [table, setTable] = useState(false);
  if (isPending) return <Skeleton className="h-80 w-full" />;
  if (error) return <Panel title="Supplier trends"><ErrorState error={error} /></Panel>;
  const charted = data.suppliers.filter((s) => s.points.length > 0);
  return (
    <Panel
      title={`Supplier trends for ${data.item_id}`}
      subtitle={`Received purchases, ${data.currency} · solid dots are deliveries, dashed lines are fitted trends (least squares) · planned on ${data.today}`}
      actions={
        <Button variant="ghost" size="sm" onClick={() => setTable((v) => !v)} aria-pressed={table}>
          {table ? <TrendingUp size={14} aria-hidden /> : <Table2 size={14} aria-hidden />}
          {table ? "Show charts" : "Show table"}
        </Button>
      }
    >
      <div className="space-y-4" data-testid="supplier-trends">
        <Legend suppliers={charted} currency={data.currency} />
        {table ? (
          <TrendTable suppliers={charted} currency={data.currency} />
        ) : (
          <div className="grid gap-5 lg:grid-cols-2">
            <div>
              <h3 className="mb-1 text-sm font-medium text-ink">Unit price</h3>
              <p className="mb-2 text-xs text-ink-3">Lower is better. Compare where each dashed line is heading, not only today&apos;s quote.</p>
              <TrendChart suppliers={charted} measure="price" currency={data.currency} />
            </div>
            <div>
              <h3 className="mb-1 text-sm font-medium text-ink">Rejected on receipt</h3>
              <p className="mb-2 text-xs text-ink-3">Share of each delivery rejected at inspection. Lower is better.</p>
              <TrendChart suppliers={charted} measure="rejection" currency={data.currency} />
            </div>
          </div>
        )}
        <ul className="space-y-1 text-sm text-ink-2" data-testid="trend-findings">
          {data.findings.map((f) => (
            <li key={f}>• {f}</li>
          ))}
        </ul>
        {[...data.excluded, ...data.suppliers.flatMap((s) => s.notes.map((n) => `${s.supplier_name}: ${n}`))].map((n) => (
          <p key={n} className="text-xs text-ink-3">{n}</p>
        ))}
        <p className="text-xs text-ink-3">
          A trend needs at least 3 deliveries over 30 days; shorter histories are listed, never extrapolated. Trendlines describe the past and are not a price forecast.
        </p>
      </div>
    </Panel>
  );
}
