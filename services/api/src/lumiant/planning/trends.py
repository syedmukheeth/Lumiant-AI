"""Supplier trends: price and quality over time per supplier for one item, with least-squares trendlines.

Every figure is computed here, deterministically, from received purchase lines; the web chart only draws it.
A trend needs at least `MIN_POINTS` deliveries spanning at least `MIN_SPAN_DAYS`; fewer is reported as
"not enough history", never extrapolated. Prices in different currencies are never mixed on one scale.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from lumiant.planning.model import DeliveryRecord, PriceRecord, Supplier

MIN_POINTS = 3
MIN_SPAN_DAYS = 30
DAYS_PER_MONTH = Decimal("30.4375")
FLAT_PCT_PER_YEAR = Decimal("1")  # |change| below 1 % a year reads as "flat"
FLAT_POINTS_PER_MONTH = Decimal("0.1")  # rejection-rate slope below 0.1 points a month reads as "flat"


def _q(v: Decimal, places: str = "0.01") -> Decimal:
    return v.quantize(Decimal(places), rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class TrendLine:
    """y = start_value at start_date, end_value at end_date (the fitted line, not the first and last points)."""

    start_date: date
    start_value: Decimal
    end_date: date
    end_value: Decimal
    slope_per_month: Decimal
    change_pct: Decimal | None  # fitted end vs fitted start; None when the start is zero
    direction: str  # rising, falling, flat
    points: int


@dataclass(frozen=True)
class TrendPoint:
    day: date
    unit_price: Decimal | None
    rejection_pct: Decimal | None
    days_late: int | None
    reference: str


@dataclass
class SupplierTrend:
    supplier_id: str
    supplier_name: str
    slot: int  # stable colour slot: by supplier id, so a filter never repaints a supplier
    points: list[TrendPoint] = field(default_factory=list)
    price_trend: TrendLine | None = None
    rejection_trend: TrendLine | None = None
    on_time_pct: Decimal | None = None
    notes: list[str] = field(default_factory=list)


@dataclass
class TrendReport:
    item_id: str
    currency: str
    suppliers: list[SupplierTrend]
    excluded: list[str]
    findings: list[str]


def fit(points: Iterable[tuple[date, Decimal]], *, flat: Decimal, relative: bool) -> TrendLine | None:
    """Ordinary least squares of value on days; `flat` is %/year when `relative`, else units/month."""
    pts = sorted(points)
    if len(pts) < MIN_POINTS or (pts[-1][0] - pts[0][0]).days < MIN_SPAN_DAYS:
        return None
    t0 = pts[0][0]
    xs = [Decimal((d - t0).days) for d, _ in pts]
    ys = [v for _, v in pts]
    n = Decimal(len(pts))
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        return None
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / sxx  # per day
    start = my - slope * mx
    end = start + slope * xs[-1]
    change = None if start == 0 else (end - start) / abs(start) * 100
    per_month = slope * DAYS_PER_MONTH
    if relative:
        years = xs[-1] / Decimal(365)
        moving = change is not None and years > 0 and abs(change) / years >= flat
    else:
        moving = abs(per_month) >= flat
    direction = "flat" if not moving else ("rising" if slope > 0 else "falling")
    return TrendLine(
        pts[0][0],
        _q(start),
        pts[-1][0],
        _q(end),
        _q(per_month, "0.001"),
        None if change is None else _q(change, "0.1"),
        direction,
        len(pts),
    )


def supplier_trends(
    item_id: str,
    *,
    prices: list[PriceRecord],
    deliveries: list[DeliveryRecord],
    suppliers: dict[str, Supplier],
) -> TrendReport:
    item_prices = [p for p in prices if p.item_id == item_id and p.kind == "purchase"]
    item_deliveries = [d for d in deliveries if d.item_id == item_id and d.received is not None]
    currencies = Counter(p.currency for p in item_prices if p.currency)
    currency = currencies.most_common(1)[0][0] if currencies else ""
    excluded = [
        f"{p.supplier_id}: purchases in {p.currency} are not shown on the {currency} price scale"
        for p in {(p.supplier_id, p.currency): p for p in item_prices if p.currency != currency}.values()
    ]
    ids = sorted({p.supplier_id for p in item_prices} | {d.supplier_id for d in item_deliveries})
    out: list[SupplierTrend] = []
    for slot, sid in enumerate(ids):
        sup = suppliers.get(sid)
        st = SupplierTrend(sid, sup.name if sup and sup.name else sid, slot)
        price_by_day = {p.day: p.price for p in item_prices if p.supplier_id == sid and p.currency == currency}
        rows: dict[date, TrendPoint] = {}
        for d in sorted((d for d in item_deliveries if d.supplier_id == sid), key=lambda d: d.received or d.promised):
            day = d.received or d.promised
            rej = None if not d.quantity_received else _q(d.quantity_rejected / d.quantity_received * 100, "0.1")
            late = (d.received - d.promised).days if d.received else None
            rows[day] = TrendPoint(day, price_by_day.get(day), rej, late, d.reference)
        for day, price in price_by_day.items():
            rows.setdefault(day, TrendPoint(day, price, None, None, ""))
        st.points = [rows[k] for k in sorted(rows)]
        st.price_trend = fit(
            [(p.day, p.unit_price) for p in st.points if p.unit_price is not None],
            flat=FLAT_PCT_PER_YEAR,
            relative=True,
        )
        st.rejection_trend = fit(
            [(p.day, p.rejection_pct) for p in st.points if p.rejection_pct is not None],
            flat=FLAT_POINTS_PER_MONTH,
            relative=False,
        )
        timed = [p for p in st.points if p.days_late is not None]
        if timed:
            st.on_time_pct = _q(Decimal(sum(1 for p in timed if (p.days_late or 0) <= 0)) / len(timed) * 100, "0.1")
        if st.price_trend is None and price_by_day:
            st.notes.append(
                f"Not enough price history for a trend ({len(price_by_day)} "
                f"purchase{'s' if len(price_by_day) != 1 else ''}; {MIN_POINTS} needed)."
            )
        out.append(st)
    findings = []
    for st in out:
        t = st.price_trend
        if t and t.direction != "flat":
            findings.append(
                f"{st.supplier_name}: price {t.direction} about "
                f"{_q(abs(t.slope_per_month), '0.1')} {currency} a month "
                f"({'+' if (t.change_pct or 0) > 0 else ''}{t.change_pct}% from {t.start_date} to {t.end_date})."
            )
        r = st.rejection_trend
        if r and r.direction != "flat":
            findings.append(
                f"{st.supplier_name}: rejection rate {r.direction} about {_q(abs(r.slope_per_month), '0.1')} "
                f"percentage points a month (fitted {r.start_value}% to {r.end_value}%)."
            )
    if not findings and out:
        findings.append("No supplier shows a clear price or quality trend for this item.")
    return TrendReport(item_id, currency, out, excluded, findings)
