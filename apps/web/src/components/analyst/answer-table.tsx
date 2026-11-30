"use client";

import { Download, Search, SlidersHorizontal, X } from "lucide-react";
import { useMemo, useState } from "react";

import { DataTable, HeadRow, Td, Th, Tr } from "@/components/ui/table";
import type { ColumnKind, TableBlock } from "@/lib/agent";
import type { Row } from "@/lib/api";

/**
 * An answer's table, under the user's control: search every column, sort by any column, filter text columns by value,
 * and download what is shown as CSV. Everything happens on the rows the server already returned — no new query, no
 * new figures — so the grounding of the answer is unchanged. Numbers sort by their exact decimal value.
 */
const MAX_FILTER_VALUES = 40;

function num(v: unknown): number | null {
  if (v === null || v === undefined || v === "") return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
}

function text(v: unknown): string {
  return v === null || v === undefined ? "" : String(v);
}

function csvCell(v: unknown): string {
  let s = text(v);
  if (/^[=+\-@\t\r]/.test(s)) s = `'${s}`; // spreadsheet formula injection guard
  return /[",\n\r]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
}

export function AnswerTable({
  block,
  cell,
  compact,
}: {
  block: TableBlock;
  cell: (kind: ColumnKind, row: Row, key: string) => React.ReactNode;
  compact?: boolean;
}) {
  const [q, setQ] = useState("");
  const [sort, setSort] = useState<{ key: string; dir: "asc" | "desc" } | null>(null);
  const [filters, setFilters] = useState<Record<string, string>>({});
  const [showFilters, setShowFilters] = useState(false);

  const filterable = useMemo(
    () =>
      block.columns
        .filter((c) => c.kind === "text")
        .map((c) => ({ ...c, values: Array.from(new Set(block.rows.map((r) => text(r[c.key])).filter(Boolean))).sort() }))
        // Only columns whose values repeat (warehouse, group, status): a filter on a unique code is just a search.
        .filter((c) => c.values.length > 1 && c.values.length <= MAX_FILTER_VALUES && c.values.length <= block.rows.length * 0.6),
    [block],
  );

  const rows = useMemo(() => {
    const needle = q.trim().toLowerCase();
    let out = block.rows.filter(
      (r) =>
        Object.entries(filters).every(([k, v]) => !v || text(r[k]) === v) &&
        (!needle || block.columns.some((c) => text(r[c.key]).toLowerCase().includes(needle))),
    );
    if (sort) {
      const col = block.columns.find((c) => c.key === sort.key);
      const numeric = col && col.kind !== "text" && col.kind !== "date";
      out = [...out].sort((a, b) => {
        const d = numeric ? (num(a[sort.key]) ?? -Infinity) - (num(b[sort.key]) ?? -Infinity) : text(a[sort.key]).localeCompare(text(b[sort.key]));
        return sort.dir === "asc" ? d : -d;
      });
    }
    return out;
  }, [block, q, filters, sort]);

  const active = Object.values(filters).filter(Boolean).length + (q.trim() ? 1 : 0);
  const download = () => {
    const lines = [block.columns.map((c) => csvCell(c.label)).join(","), ...rows.map((r) => block.columns.map((c) => csvCell(r[c.key])).join(","))];
    const blob = new Blob([`﻿${lines.join("\r\n")}`], { type: "text/csv;charset=utf-8" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `${block.title.replace(/[^\w\- ]+/g, "").trim().replace(/\s+/g, "-").toLowerCase() || "answer"}.csv`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  };

  return (
    <div className="min-w-0" data-testid="answer-table">
      <div className="mb-1.5 flex flex-wrap items-center gap-2">
        <p className="mr-auto text-dense font-medium text-ink-2">{block.title}</p>
        {block.rows.length > 3 && (
          <label className="relative">
            <span className="sr-only">Search this table</span>
            <Search size={12} className="pointer-events-none absolute top-1/2 left-2 -translate-y-1/2 text-ink-3" aria-hidden />
            <input
              value={q}
              onChange={(e) => setQ(e.target.value)}
              placeholder="Search rows"
              data-focus-frame
              className="h-7 w-32 rounded-control border border-line bg-surface pr-2 pl-6 text-xs text-ink outline-none placeholder:text-ink-3 focus:border-accent"
            />
          </label>
        )}
        {filterable.length > 0 && (
          <button
            type="button"
            onClick={() => setShowFilters((v) => !v)}
            aria-expanded={showFilters}
            className="inline-flex h-7 items-center gap-1 rounded-control border border-line px-2 text-xs text-ink-2 transition-colors hover:text-ink"
          >
            <SlidersHorizontal size={12} aria-hidden /> Filter
          </button>
        )}
        <button
          type="button"
          onClick={download}
          className="inline-flex h-7 items-center gap-1 rounded-control border border-line px-2 text-xs text-ink-2 transition-colors hover:text-ink"
          title="Download the rows shown as CSV"
        >
          <Download size={12} aria-hidden /> CSV
        </button>
      </div>
      {showFilters && (
        <div className="mb-2 flex flex-wrap items-end gap-2" data-testid="answer-table-filters">
          {filterable.map((c) => (
            <label key={c.key} className="flex flex-col gap-0.5">
              <span className="text-caption text-ink-3">{c.label}</span>
              <select
                value={filters[c.key] ?? ""}
                onChange={(e) => setFilters((f) => ({ ...f, [c.key]: e.target.value }))}
                data-focus-frame
                className="h-7 max-w-44 rounded-control border border-line bg-surface px-1.5 text-xs text-ink outline-none focus:border-accent"
              >
                <option value="">All</option>
                {c.values.map((v) => (
                  <option key={v} value={v}>
                    {v}
                  </option>
                ))}
              </select>
            </label>
          ))}
          {active > 0 && (
            <button
              type="button"
              onClick={() => {
                setFilters({});
                setQ("");
              }}
              className="inline-flex h-7 items-center gap-1 text-caption text-ink-3 hover:text-ink"
            >
              <X size={12} aria-hidden /> Reset
            </button>
          )}
        </div>
      )}
      {rows.length === 0 ? (
        <p className="text-sm text-ink-3">{block.rows.length ? "No rows match the search or filters." : "Nothing to show."}</p>
      ) : (
        <DataTable minWidth={compact ? "22rem" : "30rem"}>
          <thead>
            <HeadRow>
              {block.columns.map((c) => (
                <Th
                  key={c.key}
                  align={c.kind === "text" || c.kind === "date" ? undefined : "right"}
                  sort={{
                    active: sort?.key === c.key,
                    dir: sort?.key === c.key ? sort.dir : "desc",
                    onSort: () => setSort((s) => (s?.key === c.key ? { key: c.key, dir: s.dir === "asc" ? "desc" : "asc" } : { key: c.key, dir: c.kind === "text" ? "asc" : "desc" })),
                  }}
                >
                  {c.label}
                </Th>
              ))}
            </HeadRow>
          </thead>
          <tbody>
            {rows.map((r, i) => (
              <Tr key={i}>
                {block.columns.map((c) => (
                  <Td key={c.key} align={c.kind === "text" || c.kind === "date" ? undefined : "right"}>
                    {cell(c.kind, r, c.key)}
                  </Td>
                ))}
              </Tr>
            ))}
          </tbody>
        </DataTable>
      )}
      {(active > 0 || sort) && rows.length > 0 && (
        <p className="mt-1 text-caption text-ink-3">
          Showing {rows.length} of {block.rows.length} rows{sort ? `, sorted by ${block.columns.find((c) => c.key === sort.key)?.label.toLowerCase()}` : ""}.
        </p>
      )}
    </div>
  );
}
