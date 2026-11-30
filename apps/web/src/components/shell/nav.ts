import {
  Boxes,
  Coins,
  Compass,
  DatabaseZap,
  Factory,
  FileText,
  LayoutDashboard,
  type LucideIcon,
  MessageSquareText,
  ShieldAlert,
  ShieldCheck,
  ShoppingCart,
  Truck,
  HeartHandshake,
} from "lucide-react";

import type { Me } from "@/lib/api";

export type NavItem = {
  section: Me["sections"][number];
  href: string;
  label: string;
  icon: LucideIcon;
  /** Second key of the "G then key" shortcut. */
  key: string;
  group: "Monitor" | "Analyze" | "Plan" | "Procure" | "Govern";
};

/** Every page of the app. The API decides which sections a user gets (`Me.sections`); the UI only hides the rest. */
export const NAV: readonly NavItem[] = [
  { section: "overview", href: "/overview", label: "Overview", icon: LayoutDashboard, key: "o", group: "Monitor" },
  { section: "overview", href: "/explore", label: "Explore", icon: Compass, key: "e", group: "Monitor" },
  { section: "inventory", href: "/inventory", label: "Inventory", icon: Boxes, key: "i", group: "Analyze" },
  { section: "risks", href: "/risks", label: "Risks", icon: ShieldAlert, key: "r", group: "Analyze" },
  { section: "costs", href: "/costs", label: "Costs", icon: Coins, key: "c", group: "Analyze" },
  { section: "assistant", href: "/assistant", label: "Assistant", icon: MessageSquareText, key: "a", group: "Analyze" },
  { section: "planning", href: "/planning", label: "Orders & materials", icon: Factory, key: "n", group: "Plan" },
  { section: "procurement", href: "/purchase-plan", label: "Purchase plan", icon: ShoppingCart, key: "b", group: "Procure" },
  { section: "procurement", href: "/suppliers", label: "Supplier comparison", icon: Truck, key: "u", group: "Procure" },
  { section: "procurement", href: "/commitments", label: "Commitment protection", icon: HeartHandshake, key: "k", group: "Procure" },
  { section: "master_data", href: "/master-data", label: "Item master", icon: DatabaseZap, key: "m", group: "Govern" },
  { section: "reports", href: "/reports", label: "Reports", icon: FileText, key: "p", group: "Govern" },
  { section: "admin", href: "/admin", label: "Admin", icon: ShieldCheck, key: "d", group: "Govern" },
];

export const navFor = (sections: readonly string[]) => NAV.filter((n) => sections.includes(n.section));

/** The nav entry a path belongs to (`/costs/x` → Costs), or undefined for paths outside the app's pages. */
export const sectionFor = (pathname: string) => NAV.find((n) => pathname === n.href || pathname.startsWith(`${n.href}/`));
