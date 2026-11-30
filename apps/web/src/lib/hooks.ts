"use client";

import { useQuery } from "@tanstack/react-query";
import { useSyncExternalStore } from "react";

import {
  api,
  type AbcResult,
  type CostComparison,
  type DevUser,
  type Me,
  type BomLineView,
  type CommitmentAnalysis,
  type SupplierTrendReport,
  type PurchasePlan,
  type LeadTimeRow,
  type BalanceRow,
  type TransferSuggestion,
  type ExcessSupply,
  type PlannedOrder,
  type PlanningMeta,
  type SupplierComparisonView,
} from "@/lib/api";
import { type BalanceQuery, type RiskKind, queries } from "@/lib/queries";

export { type BalanceQuery, OVERVIEW_BELOW_REORDER, type RiskKind } from "@/lib/queries";

export const useMe = () => useQuery(queries.me());

const noop = () => () => {};

/** False during server render and hydration, true afterwards. */
export const useHydrated = () =>
  useSyncExternalStore(
    noop,
    () => true,
    () => false,
  );

/**
 * The session as seen by page content. The shell fetches the same query and may finish before a page
 * segment hydrates; reading it only after hydration keeps server and client markup identical.
 */
export function usePageMe(): Me | undefined {
  const me = useMe();
  return useHydrated() ? me.data : undefined;
}

export const useTenantMeta = (enabled = true) => useQuery({ ...queries.meta(), enabled });

export const useMetricList = () => useQuery(queries.metricList());

export const useMetric = (id: string, enabled = true) => useQuery({ ...queries.metric(id), enabled });

export const useDevUsers = () =>
  useQuery({
    queryKey: ["dev-users"],
    queryFn: () => api.get<{ users: DevUser[]; notice: string }>("/api/auth/dev-users"),
  });

export const useInventoryFilters = () => useQuery(queries.inventoryFilters());

export const useBalances = (query: BalanceQuery) => useQuery(queries.balances(query));

export const useBelowReorder = (query: { offset: number; limit: number }) => useQuery(queries.belowReorder(query));

export const useRisk = (kind: RiskKind, params: Record<string, string | number>, enabled = true) =>
  useQuery({ ...queries.risk(kind, params), enabled });

export const useDataQuality = (enabled = true) => useQuery({ ...queries.dataQuality(), enabled });

export const useCostComparison = (item: string, warehouse: string) =>
  useQuery({
    queryKey: ["cost", item, warehouse],
    queryFn: () => api.get<CostComparison>("/api/analyses/cost-comparison", { item_id: item, warehouse_id: warehouse }),
    enabled: item.length > 0 && warehouse.length > 0,
    retry: false,
  });

export const useAbc = (a: string, b: string, currency: string) =>
  useQuery({
    queryKey: ["abc", a, b, currency],
    queryFn: () => api.get<AbcResult>("/api/analyses/abc", { a, b, currency: currency || undefined }),
    // The user picks the cutoffs and presses Run; asking before that only earns a 422 for missing parameters.
    enabled: a.length > 0 && b.length > 0,
    retry: false,
  });

// ---------------------------------------------------------------------------------------- planning
export const useFulfilment = (enabled = true) => useQuery({ ...queries.fulfilment(), enabled });

export const useMaterialPlan = (enabled = true) =>
  useQuery({
    queryKey: ["planning", "material-plan"],
    queryFn: () => api.get<PlanningMeta & { planned_orders: PlannedOrder[]; excess_supply: ExcessSupply[] }>("/api/planning/material-plan"),
    enabled,
  });

export const useBomExplosion = (item: string, qty: string) =>
  useQuery({
    queryKey: ["planning", "bom", item, qty],
    queryFn: () =>
      api.get<PlanningMeta & { item_id: string; quantity: string; lines: BomLineView[]; totals: Record<string, string> }>(
        "/api/planning/bom",
        { item, qty },
      ),
    enabled: item.trim().length > 0 && Number(qty) > 0,
    retry: false,
  });

export type SupplierQuery = { item: string; qty: string; need_date?: string; policy: string };

export const useSupplierComparison = (q: SupplierQuery | null) =>
  useQuery({
    queryKey: ["planning", "suppliers", q],
    queryFn: () => api.get<SupplierComparisonView>("/api/planning/suppliers", q ?? undefined),
    enabled: !!q,
    retry: false,
  });

export const useCommitments = () => useQuery(queries.commitments());

export const usePurchasePlan = () =>
  useQuery({ queryKey: ["planning", "purchase-plan"], queryFn: () => api.get<PurchasePlan>("/api/planning/purchase-plan"), retry: false });

export const useLeadTimes = () =>
  useQuery({
    queryKey: ["planning", "lead-times"],
    queryFn: () => api.get<PlanningMeta & { rows: LeadTimeRow[]; summary: { items: number; missing: number; check: number } }>("/api/planning/lead-times"),
  });

export const useBalance = () =>
  useQuery({
    queryKey: ["planning", "balance"],
    queryFn: () =>
      api.get<PlanningMeta & { rows: BalanceRow[]; transfers: TransferSuggestion[]; summary: Partial<Record<BalanceRow["status"], number>> }>("/api/planning/balance"),
    retry: false,
  });

export const useSupplierTrends = (item: string | null) =>
  useQuery({
    queryKey: ["planning", "supplier-trends", item],
    queryFn: () => api.get<SupplierTrendReport>("/api/planning/supplier-trends", { item: item ?? "" }),
    enabled: !!item,
    retry: false,
  });

export const useCommitment = (order: string | null) =>
  useQuery({
    queryKey: ["planning", "commitment", order],
    queryFn: () => api.get<CommitmentAnalysis>("/api/planning/commitment", { order: order ?? "" }),
    enabled: !!order,
    retry: false,
  });

export const useDuplicates = (enabled = true) => useQuery({ ...queries.duplicates(), enabled });

export const useLifecycle = (enabled = true) => useQuery({ ...queries.lifecycle(), enabled });
