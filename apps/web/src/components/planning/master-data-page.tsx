"use client";

import { AlertTriangle, CheckCircle2, ChevronDown, ChevronRight, ClipboardCheck, MinusCircle, Search, XCircle } from "lucide-react";
import { useState } from "react";

import { LeadTimesView } from "@/components/planning/procurement-views";
import { Qty, RecommendationNote } from "@/components/planning/shared";
import { ErrorState, Panel, Skeleton } from "@/components/data/widget";
import { Badge } from "@/components/ui/badge";
import { PageHeader } from "@/components/ui/page-header";
import { ShowMore, useShowMore } from "@/components/ui/show-more";
import { DataTable, HeadRow, Td, Th, Tr } from "@/components/ui/table";
import { Tabs } from "@/components/ui/tabs";
import type { DuplicateFinding, DuplicateUsage } from "@/lib/api";
import { formatCount, humanize } from "@/lib/format";
import { useDuplicates, useLifecycle } from "@/lib/hooks";
import { enterDelay } from "@/lib/motion";

const TABS = [
  { id: "duplicates", label: "Duplicate items", blurb: "Item records that may describe the same product. Matched on normalised description, manufacturer part number and specifications; nothing is merged." },
  { id: "lifecycle", label: "Lifecycle review", blurb: "Which stock is still needed. An item is never called obsolete from inactivity alone: criticality, BOM use, open demand and supersession are checked." },
  { id: "lead-times", label: "Lead times", blurb: "The lead time used to plan each item, next to every supplier's quote. Missing lead times are flagged: an order for such an item cannot be dated." },
] as const;
type Tab = (typeof TABS)[number]["id"];

const VERDICT: Record<DuplicateFinding["verdict"], { label: string; tone: "signal" | "accent" | "neutral" }> = {
  probable_duplicate: { label: "Probable duplicate", tone: "signal" },
  conflict: { label: "Conflicting records", tone: "signal" },
  possible_duplicate: { label: "Possible duplicate", tone: "accent" },
  different_specification: { label: "Different specification", tone: "neutral" },
};

const MATCH: Record<string, { label: string; cls: string }> = {
  same: { label: "Same", cls: "text-ok" },
  similar: { label: "Similar", cls: "text-accent" },
  different: { label: "Different", cls: "text-signal" },
  missing: { label: "Not recorded", cls: "text-ink-3" },
};

const CHECK_ICON = { same: CheckCircle2, different: XCircle, not_recorded: MinusCircle } as const;
const CHECK_TONE = { same: "text-ok", different: "text-signal", not_recorded: "text-ink-3" } as const;

function UsageCard({ u, role }: { u: DuplicateUsage; role: "keep" | "retire" | null }) {
  const none = <span className="text-ink-3">none</span>;
  const rows: [string, React.ReactNode][] = [
    [
      "On hand",
      u.on_hand === "0" ? none : (
        <>
          <Qty value={u.on_hand} />
          {u.warehouses.length > 0 && <span className="text-ink-3"> · {u.warehouses.join(", ")}</span>}
        </>
      ),
    ],
    [
      "Open supply",
      u.open_supply_refs.length ? (
        <>
          <Qty value={u.open_supply} /> <span className="text-ink-3">({u.open_supply_refs.slice(0, 3).join(", ")})</span>
        </>
      ) : none,
    ],
    ["Customer demand", u.open_demand === "0" ? none : <Qty value={u.open_demand} />],
    ["Used in BOMs", u.used_in_boms.length ? <span className="code">{u.used_in_boms.join(", ")}</span> : none],
    ["Suppliers", u.suppliers.length ? u.suppliers.join(", ") : none],
    ["Last issued", u.last_issue ?? <span className="text-ink-3">never</span>],
  ];
  const frame = role === "keep" ? "border-ok/40 bg-ok/5" : role === "retire" ? "border-signal/35 bg-signal-soft/30" : "border-line";
  return (
    <div className={`rounded-control border p-3 ${frame}`} data-testid={`dup-usage-${u.item_id}`}>
      <div className="mb-2 flex items-center gap-2">
        <span className="code text-sm font-medium text-ink">{u.item_id}</span>
        {role === "keep" && <Badge tone="ok">Keep</Badge>}
        {role === "retire" && <Badge tone="signal">Retire</Badge>}
      </div>
      <dl className="grid grid-cols-[7.5rem_1fr] gap-x-3 gap-y-1 text-xs">
        {rows.map(([k, v]) => (
          <div key={k} className="contents">
            <dt className="text-ink-3">{k}</dt>
            <dd className="text-ink-2">{v}</dd>
          </div>
        ))}
      </dl>
    </div>
  );
}

function DuplicateCard({ f }: { f: DuplicateFinding }) {
  const [open, setOpen] = useState(false);
  const r = f.review;
  const rec = r?.recommendation;
  return (
    <li className="py-4" data-testid={`dup-${f.item_a}-${f.item_b}`}>
      <div className="flex flex-wrap items-center gap-2">
        <span className="code text-sm text-ink">{f.item_a}</span>
        <span className="text-ink-3">and</span>
        <span className="code text-sm text-ink">{f.item_b}</span>
        <Badge tone={VERDICT[f.verdict].tone}>{VERDICT[f.verdict].label}</Badge>
        <span className="text-xs text-ink-3">
          {f.confidence} confidence · {Math.round(f.similarity * 100)}% similar
        </span>
        {rec?.urgency === "high" && (
          <Badge tone="signal">
            <AlertTriangle size={11} aria-hidden />
            Both codes hold stock or orders
          </Badge>
        )}
      </div>

      {r ? (
        <>
          <div className="mt-2 rounded-control border border-line bg-surface-2/50 p-3">
            <p className="mb-1 flex items-center gap-1.5 text-xs font-medium text-ink">
              <Search size={13} aria-hidden />
              Why they were classified this way
            </p>
            <p className="text-sm text-ink-2" data-testid="dup-why">{r.summary}</p>
            <ul className="mt-2 grid gap-1 sm:grid-cols-2" aria-label="Checks made">
              {r.checks.map((c) => {
                const Icon = CHECK_ICON[c.result];
                return (
                  <li key={c.check} className="flex items-start gap-1.5 text-xs">
                    <Icon size={13} className={`mt-px shrink-0 ${CHECK_TONE[c.result]}`} aria-hidden />
                    <span>
                      <span className="font-medium text-ink">{c.check}:</span>{" "}
                      <span className="text-ink-2">{c.result === "not_recorded" ? "not recorded" : c.result}</span>
                      <span className="block text-ink-3">{c.detail}</span>
                    </span>
                  </li>
                );
              })}
            </ul>
          </div>

          {rec && (
            <div
              className={`mt-2 rounded-control border p-3 ${rec.decision === "keep_both" ? "border-line" : "border-accent/30 bg-accent-soft/40"}`}
              data-testid="dup-action"
            >
              <p className="flex flex-wrap items-center gap-1.5 text-sm font-medium text-ink">
                <ClipboardCheck size={14} aria-hidden />
                Recommended action: {rec.title}
              </p>
              {rec.keep && rec.retire && (
                <p className="mt-1 text-xs text-ink-2">
                  Keep <span className="code text-ink">{rec.keep}</span>, retire <span className="code text-ink">{rec.retire}</span>: {rec.keep_reason}.
                </p>
              )}
              <ol className="mt-2 list-decimal space-y-1 pl-5 text-xs text-ink-2">
                {rec.steps.map((s) => (
                  <li key={s}>{s}</li>
                ))}
              </ol>
            </div>
          )}

          <button
            type="button"
            className="mt-2 inline-flex items-center gap-1 text-xs font-medium text-accent hover:underline"
            aria-expanded={open}
            onClick={() => setOpen((v) => !v)}
          >
            {open ? <ChevronDown size={13} aria-hidden /> : <ChevronRight size={13} aria-hidden />}
            {open ? "Hide" : "Show"} the two records side by side
          </button>
          {open && (
            <div className="mt-2 space-y-3">
              <DataTable minWidth="36rem">
                <thead>
                  <HeadRow>
                    <Th>Field</Th>
                    <Th>
                      <span className="code">{f.item_a}</span>
                    </Th>
                    <Th>
                      <span className="code">{f.item_b}</span>
                    </Th>
                    <Th>Match</Th>
                  </HeadRow>
                </thead>
                <tbody>
                  {r.comparison.map((row) => (
                    <Tr key={row.field}>
                      <Td>
                        <span className="text-xs text-ink-3">{row.field}</span>
                      </Td>
                      <Td>
                        <span className="text-xs">{row.a}</span>
                      </Td>
                      <Td>
                        <span className="text-xs">{row.b}</span>
                      </Td>
                      <Td>
                        <span className={`text-xs font-medium ${MATCH[row.match].cls}`}>{MATCH[row.match].label}</span>
                      </Td>
                    </Tr>
                  ))}
                </tbody>
              </DataTable>
              <div className="grid gap-3 md:grid-cols-2">
                {[f.item_a, f.item_b].map((id) =>
                  r.usage[id] ? (
                    <UsageCard key={id} u={r.usage[id]} role={rec?.keep === id ? "keep" : rec?.retire === id ? "retire" : null} />
                  ) : null,
                )}
              </div>
            </div>
          )}
        </>
      ) : (
        <>
          <p className="mt-1 text-xs text-ink-2">{f.reasons.join("; ")}</p>
          <p className="mt-0.5 text-xs text-ink-3">{f.action}</p>
        </>
      )}
    </li>
  );
}

function DuplicatesView() {
  const { data, error, isPending } = useDuplicates();
  const shown = useShowMore(data?.findings ?? []);
  if (isPending) return <Skeleton className="h-64 w-full" />;
  if (error)
    return (
      <Panel title="Duplicate items">
        <ErrorState error={error} />
      </Panel>
    );
  return (
    <Panel
      title="Pairs to review"
      subtitle={`${formatCount(data.findings.length)} ${data.findings.length === 1 ? "pair" : "pairs"} in the item master · each with the evidence and a recommended action`}
    >
      {data.findings.length === 0 ? (
        <p className="text-sm text-ink-3">No probable or possible duplicates found.</p>
      ) : (
        <ul className="divide-y divide-line">
          {shown.visible.map((f) => (
            <DuplicateCard key={`${f.item_a}-${f.item_b}`} f={f} />
          ))}
        </ul>
      )}
      <ShowMore rest={shown.rest} step={shown.step} onMore={shown.more} />
      <div className="mt-3">
        <RecommendationNote>
          Review only: records are never merged, renamed or deleted automatically. The steps are for the item-master owner to carry out in the source system.
        </RecommendationNote>
      </div>
    </Panel>
  );
}

const LIFE_TONE: Record<string, "signal" | "accent" | "neutral" | "ok"> = {
  obsolete_candidate: "signal",
  expiring_action: "signal",
  superseded_run_down: "accent",
  slow_moving_review: "accent",
  critical_keep: "ok",
  active: "neutral",
};

const LIFE_ORDER = ["obsolete_candidate", "expiring_action", "superseded_run_down", "slow_moving_review", "critical_keep", "active"];

function LifecycleView() {
  const { data, error, isPending } = useLifecycle();
  const findings = [...(data?.findings ?? [])].sort((a, b) => LIFE_ORDER.indexOf(a.verdict) - LIFE_ORDER.indexOf(b.verdict));
  const shown = useShowMore(findings);
  if (isPending) return <Skeleton className="h-64 w-full" />;
  if (error) return <Panel title="Lifecycle review"><ErrorState error={error} /></Panel>;
  return (
    <Panel title="Items with stock" subtitle={`reviewed on ${data.today}`}>
      <ul className="divide-y divide-line">
        {shown.visible.map((f) => (
          <li key={f.item_id} className="py-3" data-testid={`life-${f.item_id}`}>
            <div className="flex flex-wrap items-center gap-2">
              <span className="code text-sm text-ink">{f.item_id}</span>
              <Badge tone={LIFE_TONE[f.verdict] ?? "neutral"}>{humanize(f.verdict)}</Badge>
              <span className="ml-auto text-xs text-ink-3">on hand <Qty value={f.on_hand} /></span>
            </div>
            <p className="mt-1 text-xs text-ink-2">{f.evidence.join(" · ")}</p>
            <p className="mt-0.5 text-xs text-ink-3">
              {f.action}
              {f.possible_excess && f.possible_excess !== "0" ? ` Possible excess: ${f.possible_excess}.` : ""}
            </p>
          </li>
        ))}
      </ul>
      <ShowMore rest={shown.rest} step={shown.step} onMore={shown.more} />
      <div className="mt-3"><RecommendationNote>An authorised user decides: nothing is blocked or disposed of automatically.</RecommendationNote></div>
    </Panel>
  );
}

export function MasterDataPage() {
  const [tab, setTab] = useState<Tab>("duplicates");
  const current = TABS.find((t) => t.id === tab)!;
  return (
    <div className="mx-auto max-w-[96rem] space-y-8">
      <PageHeader title="Item master" description="Master-data governance: duplicate item codes and the lifecycle of stocked items, each with the evidence behind it." />
      <Tabs label="Item master views" tabs={TABS} value={tab} onChange={setTab} className="rise" style={enterDelay(1)} />
      <p className="text-sm text-ink-2">{current.blurb}</p>
      {tab === "duplicates" ? <DuplicatesView /> : tab === "lifecycle" ? <LifecycleView /> : <LeadTimesView />}
    </div>
  );
}
