"""Phase 1: physical, usable, allocated, free and available-to-promise stock (docs/INVENTORY_ALLOCATION_AND_FREE_STOCK.md).

Expected values are worked out by hand from the demo-delta data in `synthetic/manufacturing.py`, not read back from
the engine:

- FG-VALVE-50 @ RYD1: 40 unrestricted on hand; RES-9001 holds 30 for SO-1003 → allocated 30, free 10. SO-1003 asks 60,
  30 of it reserved → 30 unreserved customer demand. PRD-5001 (released, 20 of 30 done) brings 10 more. ATP timeline
  10 → 20 → −10: a new order cannot be promised without breaking SO-1003.
- RM-CASING @ RYD1: 30 on hand, RES-9002 holds 10 for PRD-5001 (remaining 30 − 20 issued = 10, fully reserved) →
  free 20; open PO-OPEN-CAS brings 20.
- RM-SEAL @ RYD1: PRD-5001 still needs 10 seals, RES-9003 reserves 6 → 4 unreserved production demand.
- RM-SHAFT: RES-8999 is CLOSED → holds nothing.
- demo-alpha provides no reservation data → allocated and free are unknown (never zero).
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from lumiant.agent.service import AgentService
from lumiant.auth.principal import Principal
from lumiant.core.config import Settings
from lumiant.core.errors import AppError
from lumiant.planning.service import PlanningService
from lumiant.query.service import QueryService
from tests.conftest import AS_OF

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def svc(query_service: QueryService) -> PlanningService:
    return PlanningService(query_service)


@pytest.fixture(scope="module")
def agent(query_service: QueryService) -> AgentService:
    return AgentService(query_service, Settings(_env_file=None))  # type: ignore[call-arg]


def position(out: dict[str, Any], item: str, wh: str) -> dict[str, Any]:
    return next(r for r in out["rows"] if r["item_id"] == item and r["warehouse_id"] == wh)


D = Decimal


def test_valve_free_stock_and_honest_atp(svc: PlanningService, principals: dict[str, Principal]) -> None:
    out = svc.stock_position(principals["delta.admin"], item_id="FG-VALVE-50", today=AS_OF)
    v = position(out, "FG-VALVE-50", "RYD1")
    assert (D(v["physical"]), D(v["usable"]), D(v["allocated"]), D(v["free"])) == (40, 40, 30, 10)
    assert D(v["reserved_customer"]) == 30
    assert D(v["reserved_production"]) == 0
    assert D(v["incoming_production"]) == 10  # PRD-5001: 30 planned − 20 completed
    assert D(v["unreserved_customer_demand"]) == 30  # SO-1003 60 − 30 already reserved (not counted twice)
    assert [D(s["cumulative"]) for s in v["atp_timeline"]] == [10, 20, -10]
    assert D(v["atp_now"]) == -10  # existing commitments exceed free stock + supply
    assert [o["order_id"] for o in v["producing"]] == ["PRD-5001"]  # PRD-5002 is planned for the pump, not here
    assert out["reservations_provided"] is True


def test_component_commitments_and_production_use(svc: PlanningService, principals: dict[str, Principal]) -> None:
    out = svc.stock_position(principals["delta.admin"], today=AS_OF)
    casing = position(out, "RM-CASING", "RYD1")
    assert (D(casing["usable"]), D(casing["allocated"]), D(casing["free"])) == (30, 10, 20)
    assert D(casing["incoming_purchase"]) == 20
    use = casing["production_use"][0]
    assert (use["production_order"], D(use["remaining"]), D(use["reserved"]), D(use["unreserved"])) == (
        "PRD-5001",
        10,
        10,
        0,
    )
    seal = position(out, "RM-SEAL", "RYD1")
    assert (D(seal["physical"]), D(seal["usable"]), D(seal["free"])) == (38, 30, 24)
    assert D(seal["not_usable"]["expired"]) == 8  # lot L-SEAL-00 expired: never usable
    assert D(seal["reserved_production"]) == 6
    assert D(seal["unreserved_production_demand"]) == 4
    shaft = position(out, "RM-SHAFT", "RYD1")
    assert D(shaft["allocated"]) == 0  # the closed reservation holds nothing
    assert out["summary"]["over_allocated"] == 0


def test_mrp_uses_reservations_without_double_counting(svc: PlanningService, principals: dict[str, Principal]) -> None:
    lines = {ln["key"]: ln for ln in svc.fulfilment(principals["delta.admin"], today=AS_OF)["lines"]}
    # SO-1003's own reservation is not deducted again: 40 in stock + 10 from PRD-5001 + 10 more planned = 60.
    assert lines["SO-1003/10"]["on_time"] is True
    plan = svc.material_plan(principals["delta.admin"], today=AS_OF)["planned_orders"]
    valve = [r for r in plan if r["item_id"] == "FG-VALVE-50" and r["warehouse_id"] == "RYD1"]
    assert sum(D(r["net"]) for r in valve) == 10  # 60 − 40 on hand − 10 from the released production order


def test_missing_reservation_data_is_unknown_not_zero(
    svc: PlanningService, principals: dict[str, Principal], agent: AgentService
) -> None:
    out = svc.stock_position(principals["alpha.admin"])
    assert out["reservations_provided"] is False
    r = out["rows"][0]
    assert r["allocated"] is None
    assert r["free"] is None
    assert any("Reservation / allocation data is not provided" in g for g in r["gaps"])
    ans = agent.chat(principals["alpha.admin"], "How much free stock do we have?")
    assert [c["name"] for c in ans["tool_calls"]] == ["free_stock"]
    assert "cannot be calculated" in ans["answer"]
    assert "free 0" not in ans["answer"]


def test_scope_and_unknown_item(svc: PlanningService, principals: dict[str, Principal]) -> None:
    out = svc.stock_position(principals["delta.planner"], today=AS_OF)  # Riyadh only
    assert {r["warehouse_id"] for r in out["rows"]} == {"RYD1"}
    with pytest.raises(AppError) as exc:
        svc.stock_position(principals["delta.admin"], item_id="NO-SUCH-ITEM", today=AS_OF)
    assert exc.value.status_code == 404


@pytest.mark.parametrize(
    ("question", "item"),
    [
        ("How much free stock do we have of FG-VALVE-50?", "FG-VALVE-50"),
        ("How much stock is allocated?", None),
        ("What stock remains for new orders?", None),
        ("how much of FG-VALVE-50 is already committed", "FG-VALVE-50"),
        ("Which production orders are using RM-CASING?", "RM-CASING"),
        ("What is the stock position of RM-SEAL?", "RM-SEAL"),
        ("Can we take a new order of 5 FG-VALVE-50 without affecting existing commitments?", "FG-VALVE-50"),
    ],
)
def test_assistant_routes_free_stock_questions(
    agent: AgentService, principals: dict[str, Principal], question: str, item: str | None
) -> None:
    out = agent.chat(principals["delta.admin"], question)
    assert [c["name"] for c in out["tool_calls"]] == ["free_stock"], out["answer"]
    assert out["tool_calls"][0]["args"].get("item_id") == item
    assert out["grounding"]["passed"], out["grounding"]


def test_assistant_answer_states_the_breakdown(agent: AgentService, principals: dict[str, Principal]) -> None:
    out = agent.chat(principals["delta.admin"], "How much free stock do we have of RM-CASING?")
    a = out["answer"]
    assert "physical 30 EA, usable 30, allocated 10 (10 for production (PRD-5001)), free 20 EA" in a
    assert "Data as of" in a
    blocks = {b["title"] for b in out["blocks"]}
    assert "Production orders using this stock" in blocks


def test_new_order_promise_is_honest(agent: AgentService, principals: dict[str, Principal]) -> None:
    out = agent.chat(
        principals["delta.admin"], "Can we take a new order of 5 FG-VALVE-50 without affecting existing commitments?"
    )
    answer = out["answer"]
    # Riyadh's free 10 is needed by SO-1003 (ATP −10); Dammam has 160 free and nothing committed.
    assert "can be promised without touching existing commitments from DMM1" in answer
    cannot = answer[answer.index(" From ") :]
    assert "RYD1" in cannot.split(" it cannot")[0]  # Riyadh is listed among the warehouses that cannot promise
    assert "DMM1" not in cannot.split(" it cannot")[0]
    assert "cannot be covered by stock and planned supply on record" in answer
    assert out["grounding"]["passed"], out["grounding"]


def test_production_use_question_without_an_item_asks(agent: AgentService, principals: dict[str, Principal]) -> None:
    out = agent.chat(principals["delta.admin"], "Which production orders are using this material?")
    assert out["kind"] == "clarify"
