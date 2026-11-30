"use client";

import { useQuery } from "@tanstack/react-query";
import { Filter, X } from "lucide-react";
import { useState } from "react";

import { type AnalystFilters, clearAnalystFilters, setAnalystFilter, useAnalystSelector } from "@/components/analyst/store";
import { Select } from "@/components/ui/field";
import { humanize } from "@/lib/format";
import { queries } from "@/lib/queries";

/**
 * The Analyst's filters: the user decides which warehouse, item group, ABC class, stage and stock status every answer
 * covers. They are sent with each question as screen context; the server applies them to every analysis that accepts
 * them (and says so when one cannot), checks the warehouse against the user's scope, and never widens access.
 */
const KEYS: { key: keyof AnalystFilters; label: string }[] = [
  { key: "warehouse_id", label: "Warehouse" },
  { key: "item_group", label: "Item group" },
  { key: "abc_class", label: "ABC class" },
  { key: "stage", label: "Stage" },
  { key: "stock_status", label: "Stock status" },
];

export function activeFilters(f: AnalystFilters): { key: keyof AnalystFilters; label: string; value: string }[] {
  return KEYS.filter((k) => f[k.key]).map((k) => ({ ...k, value: f[k.key] as string }));
}

/** Read-only chips: which filters a question was asked with. */
export function FilterChips({ filters, testId }: { filters: AnalystFilters; testId?: string }) {
  const active = activeFilters(filters);
  if (!active.length) return null;
  return (
    <div className="flex flex-wrap items-center gap-1" data-testid={testId}>
      <Filter size={11} className="text-ink-3" aria-hidden />
      {active.map((a) => (
        <span key={a.key} className="rounded-full border border-line bg-surface px-1.5 py-px text-caption text-ink-2">
          {a.label}: <span className="text-ink">{a.key === "stage" || a.key === "stock_status" ? humanize(a.value) : a.value}</span>
        </span>
      ))}
    </div>
  );
}

export function AnalystFilterBar({ compact }: { compact?: boolean }) {
  const filters = useAnalystSelector((s) => s.filters);
  const options = useQuery(queries.inventoryFilters());
  const active = activeFilters(filters);
  const [open, setOpen] = useState(!compact);
  const lists: Record<keyof AnalystFilters, { value: string; label: string }[]> = {
    warehouse_id: (options.data?.warehouses ?? []).map((w) => ({ value: w.id, label: w.name ? `${w.id} · ${w.name}` : w.id })),
    item_group: (options.data?.item_groups ?? []).map((v) => ({ value: v, label: v })),
    abc_class: (options.data?.abc_classes ?? []).map((v) => ({ value: v, label: v })),
    stage: (options.data?.stages ?? []).map((v) => ({ value: v, label: humanize(v) })),
    stock_status: (options.data?.stock_statuses ?? []).map((v) => ({ value: v, label: humanize(v) })),
  };
  return (
    <div className={compact ? "border-b border-line px-4 py-2" : "rounded-panel border border-line bg-surface p-3"} data-testid="analyst-filters">
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          aria-expanded={open}
          className="inline-flex items-center gap-1.5 text-dense font-medium text-ink-2 transition-colors hover:text-ink"
        >
          <Filter size={13} aria-hidden />
          Filters{active.length ? ` (${active.length})` : ""}
        </button>
        {!open && <FilterChips filters={filters} />}
        {!compact && <span className="text-xs text-ink-3">Every answer covers only what you choose here.</span>}
        {active.length > 0 && (
          <button type="button" onClick={clearAnalystFilters} className="ml-auto inline-flex items-center gap-1 text-caption text-ink-3 transition-colors hover:text-ink">
            <X size={12} aria-hidden /> Clear all
          </button>
        )}
      </div>
      {open && (
        <div className={`mt-2 grid gap-2 ${compact ? "grid-cols-2" : "grid-cols-2 sm:grid-cols-3 lg:grid-cols-5"}`}>
          {KEYS.filter((k) => lists[k.key].length > 0 || filters[k.key]).map((k) => (
            <label key={k.key} className="flex min-w-0 flex-col gap-1">
              <span className="text-caption text-ink-3">{k.label}</span>
              <Select
                size="sm"
                value={filters[k.key] ?? ""}
                onChange={(e) => setAnalystFilter(k.key, e.target.value || undefined)}
                aria-label={`Filter answers by ${k.label.toLowerCase()}`}
                className="w-full [&>select]:w-full"
              >
                <option value="">All</option>
                {lists[k.key].map((o) => (
                  <option key={o.value} value={o.value}>
                    {o.label}
                  </option>
                ))}
              </Select>
            </label>
          ))}
          {options.isPending && <span className="text-xs text-ink-3">Loading filter values…</span>}
        </div>
      )}
    </div>
  );
}
