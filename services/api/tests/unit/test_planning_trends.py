"""Supplier trend maths: least-squares fit, minimum history, currency separation, stable colour slots."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from lumiant.planning.model import DeliveryRecord, PriceRecord, Supplier
from lumiant.planning.trends import fit, supplier_trends

D0 = date(2026, 1, 1)


def series(values: list[str], step: int = 30) -> list[tuple[date, Decimal]]:
    return [(D0 + timedelta(days=step * i), Decimal(v)) for i, v in enumerate(values)]


def test_fit_recovers_an_exact_line() -> None:
    t = fit(series(["100", "103", "106", "109"]), flat=Decimal(1), relative=True)
    assert t is not None
    assert t.start_value == Decimal("100.00")
    assert t.end_value == Decimal("109.00")
    assert t.slope_per_month == Decimal("3.044")  # 3 per 30 days, expressed per average month
    assert t.change_pct == Decimal("9.0")
    assert t.direction == "rising"


def test_fit_reads_small_moves_as_flat_and_falls() -> None:
    flat = fit(series(["100", "100.1", "100", "100.1"]), flat=Decimal(1), relative=True)
    assert flat is not None
    assert flat.direction == "flat"
    down = fit(series(["10", "8", "6"]), flat=Decimal("0.1"), relative=False)
    assert down is not None
    assert down.direction == "falling"


def test_fit_needs_three_points_over_thirty_days() -> None:
    assert fit(series(["1", "2"]), flat=Decimal(1), relative=True) is None
    assert fit(series(["1", "2", "3"], step=10), flat=Decimal(1), relative=True) is None  # 20-day span


def test_report_keeps_currencies_apart_and_slots_stable() -> None:
    prices = [PriceRecord("S-B", "X", d, v, "SAR") for d, v in series(["10", "11", "12"])]
    prices += [PriceRecord("S-A", "X", d, v, "SAR") for d, v in series(["20", "20", "20"])]
    prices += [PriceRecord("S-C", "X", D0, Decimal(5), "USD")]
    deliveries = [
        DeliveryRecord("S-B", "X", f"PO{i}", d, d + timedelta(days=i), Decimal(10), Decimal(10), Decimal(i))
        for i, (d, _) in enumerate(series(["0", "0", "0"]))
    ]
    r = supplier_trends("X", prices=prices, deliveries=deliveries, suppliers={"S-B": Supplier("S-B", "Bee")})
    assert r.currency == "SAR"
    assert any("S-C" in e and "USD" in e for e in r.excluded)  # never drawn on the SAR scale
    by_id = {s.supplier_id: s for s in r.suppliers}
    assert [s.supplier_id for s in r.suppliers] == ["S-A", "S-B", "S-C"]  # slot follows the id, not the rank
    assert by_id["S-B"].supplier_name == "Bee"
    assert by_id["S-B"].price_trend is not None
    assert by_id["S-B"].price_trend.direction == "rising"
    assert by_id["S-B"].rejection_trend is not None
    assert by_id["S-B"].rejection_trend.direction == "rising"  # 0 %, 10 %, 20 %
    assert by_id["S-B"].on_time_pct == Decimal("33.3")  # only the first delivery was on time
    assert by_id["S-A"].price_trend is not None
    assert by_id["S-A"].price_trend.direction == "flat"
    assert by_id["S-C"].price_trend is None
    assert any(f.startswith("Bee: price rising") for f in r.findings)
