"""Why two item records were classified as duplicates, and what the company should do about it.

`duplicates.compare` decides the verdict; this module explains it for a person: a side-by-side comparison of the two
records, every check that was made (passed or failed), how each record is used (stock, BOMs, open orders, suppliers,
last movement) and a recommended action with concrete steps. Nothing is merged, renamed or blocked by the platform:
the steps are for the item-master owner to carry out in the source system after review.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from lumiant.planning.duplicates import SPEC_KEYS, DuplicateFinding, normalize, numbers
from lumiant.planning.model import ZERO, Item, PlanningData, SupplierOffer


@dataclass(frozen=True)
class FieldRow:
    field: str
    a: str
    b: str
    match: str  # same, similar, different, missing


@dataclass(frozen=True)
class Check:
    check: str
    result: str  # same, different, not_recorded
    detail: str


@dataclass
class Usage:
    item_id: str
    on_hand: Decimal = ZERO
    warehouses: list[str] = field(default_factory=list)
    open_supply: Decimal = ZERO
    open_supply_refs: list[str] = field(default_factory=list)
    open_demand: Decimal = ZERO
    used_in_boms: list[str] = field(default_factory=list)  # parent items
    suppliers: list[str] = field(default_factory=list)
    last_issue: date | None = None


@dataclass
class Recommendation:
    decision: str  # merge, review_then_merge, correct_master_data, check_units, keep_both
    title: str
    keep: str | None = None
    retire: str | None = None
    keep_reason: str = ""
    steps: list[str] = field(default_factory=list)
    urgency: str = "normal"  # high when both codes carry stock or open orders (cost is being duplicated now)


@dataclass
class DuplicateReview:
    summary: str
    comparison: list[FieldRow]
    checks: list[Check]
    usage: dict[str, Usage]
    recommendation: Recommendation


def _txt(v: object) -> str:
    return "" if v is None else str(v).strip()


def _row(name: str, a: str, b: str, *, normalise: bool = False) -> FieldRow:
    if not a or not b:
        return FieldRow(name, a or "—", b or "—", "missing")
    same = (normalize(a) == normalize(b)) if normalise else a.upper() == b.upper()
    return FieldRow(name, a, b, "same" if same else "different")


def usage_of(
    item_id: str, data: PlanningData, offers: list[SupplierOffer], last_issue: dict[str, date | None]
) -> Usage:
    u = Usage(item_id)
    for s in data.stock:
        if s.item_id == item_id and s.quantity:
            u.on_hand += s.quantity
            if s.warehouse_id not in u.warehouses:
                u.warehouses.append(s.warehouse_id)
    for sp in data.supply:
        if sp.item_id == item_id and sp.quantity:
            u.open_supply += sp.quantity
            u.open_supply_refs.append(sp.reference)
    for d in data.demand:
        if d.item_id == item_id and d.kind == "customer_order":
            u.open_demand += d.quantity
    for bom in data.boms:
        if (
            bom.status != "obsolete"
            and any(ln.component_id == item_id for ln in bom.lines)
            and bom.item_id not in u.used_in_boms
        ):
            u.used_in_boms.append(bom.item_id)
    u.suppliers = sorted({o.supplier_id for o in offers if o.item_id == item_id})
    u.last_issue = last_issue.get(item_id)
    return u


def _weight(u: Usage) -> tuple[int, Decimal, int, date]:
    """Which code to keep: the one other records depend on most (BOMs, then stock, then open orders, then use)."""
    return (
        len(u.used_in_boms),
        u.on_hand,
        len(u.open_supply_refs) + (1 if u.open_demand else 0),
        u.last_issue or date.min,
    )


def _fmt(q: Decimal) -> str:
    return f"{q.normalize():f}"


def review(f: DuplicateFinding, a: Item, b: Item, ua: Usage, ub: Usage) -> DuplicateReview:
    comparison = [
        _row("Item code", a.item_id, b.item_id),
        _row("Description", a.description, b.description, normalise=True),
        _row("Manufacturer", a.manufacturer, b.manufacturer),
        _row("Manufacturer part no.", a.mpn.replace("-", ""), b.mpn.replace("-", "")),
        _row("Base unit", a.base_uom, b.base_uom),
        _row("Item group", a.item_group, b.item_group),
        _row("Stage", a.stage, b.stage),
    ]
    comparison[0] = FieldRow("Item code", a.item_id, b.item_id, "different")  # two codes is the point
    if comparison[1].match == "different" and f.similarity >= 0.85:
        comparison[1] = FieldRow("Description", a.description, b.description, "similar")
    for k in SPEC_KEYS:
        if a.attributes.get(k) or b.attributes.get(k):
            comparison.append(_row(k.capitalize(), _txt(a.attributes.get(k)), _txt(b.attributes.get(k))))

    na, nb = normalize(a.description), normalize(b.description)
    num_a, num_b = numbers(na), numbers(nb)
    checks = []
    if a.mpn and b.mpn:
        same_mpn = a.mpn.replace("-", "").upper() == b.mpn.replace("-", "").upper()
        checks.append(Check("Manufacturer part number", "same" if same_mpn else "different", f"{a.mpn} / {b.mpn}"))
    else:
        checks.append(Check("Manufacturer part number", "not_recorded", "not maintained on both records"))
    checks.append(
        Check(
            "Description",
            "same" if na == nb else ("different" if f.similarity < 0.85 else "same"),
            f"normalised: “{na}” / “{nb}” ({int(f.similarity * 100)}% similar)",
        )
    )
    checks.append(
        Check(
            "Numbers in the description (sizes, ratings)",
            "same" if num_a == num_b else "different",
            f"{' '.join(num_a) or 'none'} / {' '.join(num_b) or 'none'}",
        )
    )
    compared = [k for k in SPEC_KEYS if a.attributes.get(k) and b.attributes.get(k)]
    differing = [k for k in compared if a.attributes[k].upper() != b.attributes[k].upper()]
    if compared:
        checks.append(
            Check(
                "Technical attributes",
                "different" if differing else "same",
                ", ".join(f"{k}: {a.attributes[k]} vs {b.attributes[k]}" for k in differing)
                if differing
                else ", ".join(compared) + " match",
            )
        )
    else:
        checks.append(Check("Technical attributes", "not_recorded", "no shared technical attributes to compare"))
    checks.append(
        Check(
            "Unit of measure",
            "same" if (a.base_uom or "") == (b.base_uom or "") else "different",
            f"{a.base_uom or '—'} / {b.base_uom or '—'}",
        )
    )

    passed = [c.check.lower() for c in checks if c.result == "same"]
    failed = [c.check.lower() for c in checks if c.result == "different"]
    verdict = f.verdict.replace("_", " ")
    summary = (
        f"{a.item_id} and {b.item_id} were classified as a {verdict} ({f.confidence} confidence) because "
        + "; ".join(f.reasons)
        + "."
    )
    if passed:
        summary += " Matching: " + ", ".join(passed) + "."
    if failed:
        summary += " Not matching: " + ", ".join(failed) + "."

    keep, retire = (a, b) if _weight(ua) >= _weight(ub) else (b, a)
    uk, ur = (ua, ub) if keep is a else (ub, ua)
    why_keep = []
    if len(uk.used_in_boms) > len(ur.used_in_boms):
        why_keep.append(f"used in {len(uk.used_in_boms)} BOM(s) vs {len(ur.used_in_boms)}")
    if uk.on_hand > ur.on_hand:
        why_keep.append(f"holds more stock ({_fmt(uk.on_hand)} vs {_fmt(ur.on_hand)})")
    if not why_keep:
        why_keep.append("it is referenced at least as much as the other code (ties keep the older code)")
    both_active = (ua.on_hand > 0 or ua.open_supply_refs) and (ub.on_hand > 0 or ub.open_supply_refs)

    if f.verdict in ("probable_duplicate", "possible_duplicate"):
        steps = []
        if f.verdict == "possible_duplicate":
            steps.append(
                "Confirm with engineering or quality that both codes are the same physical product "
                "(drawing, specification or supplier part number). If they are not, add the distinguishing "
                "attribute to both descriptions and stop here."
            )
        steps.append(f"Keep {keep.item_id}; block {retire.item_id} for new purchase orders, BOMs and sales.")
        if ur.on_hand:
            steps.append(
                f"Transfer the {_fmt(ur.on_hand)} {retire.base_uom} on hand under {retire.item_id}"
                f" ({', '.join(ur.warehouses)}) to {keep.item_id} with a stock reclassification posting."
            )
        if ur.open_supply_refs:
            steps.append(f"Switch or close the open supply on {retire.item_id}: {', '.join(ur.open_supply_refs[:5])}.")
        if ur.used_in_boms:
            steps.append(
                f"Replace {retire.item_id} with {keep.item_id} in the BOMs of {', '.join(ur.used_in_boms[:6])}."
            )
        if ur.suppliers:
            steps.append(f"Move supplier records ({', '.join(ur.suppliers)}) and price agreements to {keep.item_id}.")
        steps.append(
            f"Once {retire.item_id} has no stock and no open orders, mark it obsolete (keep its history for audit)."
        )
        rec = Recommendation(
            "merge" if f.verdict == "probable_duplicate" else "review_then_merge",
            "Merge into one code" if f.verdict == "probable_duplicate" else "Review, then merge if confirmed",
            keep.item_id,
            retire.item_id,
            "; ".join(why_keep),
            steps,
            "high" if both_active else "normal",
        )
    elif f.verdict == "conflict" and differing:
        rec = Recommendation(
            "correct_master_data",
            "Correct the master data",
            steps=[
                "Same manufacturer part number but contradicting attributes: "
                + ", ".join(f"{k} {a.attributes[k]} vs {b.attributes[k]}" for k in differing)
                + ".",
                "Check the manufacturer's datasheet to decide which values are right, and correct the wrong record.",
                "Then re-run this review: if the records match afterwards, merge them as above.",
                "Do not substitute one for the other until the data is corrected.",
            ],
        )
    elif f.verdict == "conflict":
        rec = Recommendation(
            "check_units",
            "Check the unit of measure",
            steps=[
                f"The records look like the same product kept in different units ({a.base_uom} vs {b.base_uom}).",
                "Confirm the conversion factor with purchasing; if it is the same product, merge with that conversion.",
                "Until then, do not compare their prices or stock directly.",
            ],
        )
    else:
        rec = Recommendation(
            "keep_both",
            "No merge: different products",
            steps=[
                "The wording is similar but the specification differs, so these are different products.",
                "No action is required. Optionally make the descriptions clearer so they are not confused.",
            ],
        )
    usage = {a.item_id: ua, b.item_id: ub}
    return DuplicateReview(summary, comparison, checks, usage, rec)
