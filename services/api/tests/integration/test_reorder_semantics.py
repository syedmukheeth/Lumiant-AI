"""Release-blocking regression (owner's screenshot, 2026-12-06): "nearing" reorder is not "below" reorder.

The assistant answered "How many stock items are nearing their reorder levels?" with the below-reorder count, and
stated a total of 80 next to a 15-row table without saying so. These tests pin the corrected behaviour:

- "nearing" uses the organisation's explicit proximity rule (`policies.reorder_near_pct`) or a % the user states,
  and asks which proximity is meant when neither exists — it never silently answers "below" instead;
- counts are independently recomputed in Python from the raw policy and stock rows (not with the analysis's SQL);
- item–warehouse pairs and distinct items are both reported, and a truncated table says how many it shows.
"""

from __future__ import annotations

import json
from collections import defaultdict
from decimal import Decimal
from typing import Any

import pytest
import sqlalchemy as sa

from lumiant.agent.service import AgentService
from lumiant.auth.principal import Principal
from lumiant.core.config import Settings
from lumiant.query.service import QueryService

pytestmark = pytest.mark.integration

SCREENSHOT_QUESTION = "How many stock items are nearing their reorder levels?"


@pytest.fixture(scope="module")
def agent(query_service: QueryService) -> AgentService:
    return AgentService(query_service, Settings(_env_file=None))  # type: ignore[call-arg]


def ground_truth(query_service: QueryService, tenant: str, pct: Decimal) -> dict[str, Any]:
    """Recompute below / nearing pairs from raw rows in Python, independent of the analysis SQL."""
    mapping = query_service.mapping(tenant)
    engine = query_service.connectors.get(tenant)._engine  # type: ignore[attr-defined]
    rp, sb, it = (mapping.table(d) for d in ("reorder_policy", "stock_balance", "item"))

    def col(ds: str, name: str, table: Any) -> Any:
        return mapping.column_expr(ds, name, table)

    with engine.connect() as conn:
        base_uom = {
            r[0]: r[1] for r in conn.execute(sa.select(col("item", "item_id", it), col("item", "base_uom", it)))
        }
        on_hand: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
        for item, wh, qty, uom in conn.execute(
            sa.select(
                col("stock_balance", "item_id", sb),
                col("stock_balance", "warehouse_id", sb),
                col("stock_balance", "quantity", sb),
                col("stock_balance", "uom", sb),
            )
        ):
            if uom == base_uom.get(item):  # same unit rule as the analysis: never mix units
                on_hand[(item, wh)] += Decimal(str(qty))
        policies = list(
            conn.execute(
                sa.select(
                    col("reorder_policy", "item_id", rp),
                    col("reorder_policy", "warehouse_id", rp),
                    col("reorder_policy", "reorder_level", rp),
                )
            )
        )
    below, near = set(), set()
    for item, wh, level in policies:
        if level is None:
            continue
        lvl, qty = Decimal(str(level)), on_hand.get((item, wh), Decimal(0))
        if qty < lvl:
            below.add((item, wh))
        elif lvl > 0 and qty <= lvl * (1 + pct / 100):
            near.add((item, wh))
    return {
        "below_pairs": len(below),
        "near_pairs": len(near),
        "near_items": len({i for i, _ in near}),
        "below_items": len({i for i, _ in below}),
    }


def test_screenshot_question_answers_nearing_not_below(
    agent: AgentService, principals: dict[str, Principal], query_service: QueryService
) -> None:
    out = agent.chat(principals["alpha.admin"], SCREENSHOT_QUESTION)  # demo-alpha: reorder_near_pct = 20
    assert [c["name"] for c in out["tool_calls"]] == ["near_reorder"], out["answer"]
    truth = ground_truth(query_service, "demo-alpha", Decimal(20))
    assert truth["near_pairs"] != truth["below_pairs"]  # the test can tell the two answers apart
    answer = out["answer"]
    assert answer.startswith(f"{truth['near_pairs']} item–warehouse pairs ({truth['near_items']} distinct items)")
    assert "nearing their reorder level" in answer
    assert "within 20% above the level (your organisation's configured rule)" in answer
    assert f"{truth['below_pairs']} pairs are already below" in answer  # below stays a separate, labelled figure
    rows = out["blocks"][0]["rows"]
    assert len(rows) <= truth["near_pairs"]
    if len(rows) < truth["near_pairs"]:
        assert f"shows the {len(rows)} closest, out of {truth['near_pairs']}" in answer
    for r in rows:  # every displayed row really is in the band
        on_hand, level = Decimal(r["on_hand"]), Decimal(r["reorder_level"])
        assert level <= on_hand <= level * Decimal("1.2")
    assert out["grounding"]["passed"], out["grounding"]


def test_nearing_without_a_rule_asks_which_proximity(agent: AgentService, principals: dict[str, Principal]) -> None:
    out = agent.chat(principals["beta.admin"], SCREENSHOT_QUESTION)  # demo-beta has no proximity rule
    assert out["kind"] == "clarify"
    assert out["tool_calls"] == []
    labels = [c["label"] for c in out["choices"]]
    assert "Items within 10% above their reorder level" in labels
    assert "Items already below their reorder level" in labels
    # Picking a choice sends its label as the next question: it must resolve to the stated proximity.
    picked = agent.chat(principals["beta.admin"], "Items within 10% above their reorder level")
    assert picked["tool_calls"][0]["name"] == "near_reorder"
    assert Decimal(str(picked["tool_calls"][0]["args"]["within_pct"])) == Decimal(10)
    assert "within 10% above the level (the proximity you asked for)" in picked["answer"]
    below = agent.chat(principals["beta.admin"], "Items already below their reorder level")
    assert below["tool_calls"][0]["name"] == "below_reorder"


def test_user_stated_proximity_overrides_the_rule(
    agent: AgentService, principals: dict[str, Principal], query_service: QueryService
) -> None:
    out = agent.chat(principals["alpha.admin"], "Which items are within 5% of their reorder level?")
    assert out["tool_calls"][0]["name"] == "near_reorder"
    truth = ground_truth(query_service, "demo-alpha", Decimal(5))
    assert out["answer"].startswith(f"{truth['near_pairs']} item–warehouse pairs")


def test_below_answer_reports_items_and_truncation(
    agent: AgentService, principals: dict[str, Principal], query_service: QueryService
) -> None:
    out = agent.chat(principals["alpha.admin"], "Which items are below reorder level?")
    assert out["tool_calls"][0]["name"] == "below_reorder"
    truth = ground_truth(query_service, "demo-alpha", Decimal(20))
    assert out["answer"].startswith(
        f"{truth['below_pairs']} item–warehouse pairs ({truth['below_items']} distinct items) are below"
    )
    rows = out["blocks"][0]["rows"]
    if len(rows) < truth["below_pairs"]:
        assert (
            f"The table shows the {len(rows)} with the lowest coverage, out of {truth['below_pairs']}." in out["answer"]
        )


@pytest.mark.parametrize(
    "question",
    [
        "Which materials are close to their reorder point?",
        "items about to hit their reorder level",
        "what stock is approaching re-order level",
        "show me items getting close to reorder",
        "how many items are nearly at reorder level in 1100",
    ],
)
def test_nearing_wordings_route_to_nearing(
    agent: AgentService, principals: dict[str, Principal], question: str
) -> None:
    out = agent.chat(principals["alpha.admin"], question)
    assert [c["name"] for c in out["tool_calls"]] == ["near_reorder"], out["answer"]
    assert out["grounding"]["passed"]


def test_nearing_respects_scope(agent: AgentService, principals: dict[str, Principal]) -> None:
    out = agent.chat(principals["alpha.north_manager"], SCREENSHOT_QUESTION)
    assert out["tool_calls"][0]["name"] == "near_reorder"
    allowed = principals["alpha.north_manager"].scope.ids
    for r in out["blocks"][0]["rows"]:
        assert r["warehouse_id"] in allowed
    assert "alpha.admin" not in json.dumps(out)
