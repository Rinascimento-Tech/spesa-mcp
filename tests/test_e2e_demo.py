"""End-to-end test for SPESA-4: full voice-first supermarket demo (empty fridge -> Coop -> Lidl -> checkout)."""

from pathlib import Path

from spesa_mcp.db import SpesaDB
from spesa_mcp.offers import load_offers_from_json
from spesa_mcp.planner import ShoppingPlanner


def test_full_supermarket_voice_demo(tmp_path: Path):
    db = SpesaDB(tmp_path / "demo.db")

    sample_offers = Path(__file__).resolve().parents[1] / "data" / "sample_offers.json"
    loaded = load_offers_from_json(db, sample_offers)
    assert loaded == 4

    # Seed usual household staples
    for name, price, store in [
        ("Latte intero", 1.80, "Coop"),
        ("Pasta di semola", 1.90, "Coop"),
        ("Olio extravergine", 9.90, "Coop"),
        ("Uova allevate a terra", 2.80, "Lidl"),
        ("Ricotta fresca", 1.80, "Lidl"),
    ]:
        db.upsert_habit(name, avg_price=price, default_store=store, increment=5)

    planner = ShoppingPlanner(db)

    # 1. Empty fridge -> "Devo fare la spesa"
    plan = planner.plan_shopping_trip(on_date="2026-12-22")
    assert plan["estimated_savings_eur"] == 5.00
    assert "Coop" in plan["voice_response"]
    assert "Lidl" in plan["voice_response"]
    assert "5 euro" in plan["voice_response"]

    # 2. At Coop -> "Cosa dovevo comprare?"
    at_coop = planner.get_remaining_items(current_store="Coop")
    assert len(at_coop["remaining_here"]) == 3
    assert "Lidl" in at_coop["other_stores"]
    assert "Ti ricordi che devi andare da Lidl" in at_coop["voice_response"]

    # 3. Check off Coop items -> assistant reminds of Lidl
    m1 = planner.mark_in_cart(["olio", "latte", "pasta"], current_store="Coop")
    assert len(m1["checked"]) == 3
    assert "Lidl" in m1["voice_response"]

    # 4. At Lidl -> check off remaining items
    m2 = planner.mark_in_cart(["uova", "ricotta"], current_store="Lidl")
    assert len(m2["checked"]) == 2
    assert m2["remaining_count"] == 0
    assert "cassa" in m2["voice_response"].lower()

    # 5. At checkout -> exact savings summary
    done = planner.finish_trip()
    assert done["total_saved_eur"] == 5.00
    assert done["items_missed"] == []
    assert done["voice_response"] == "Hai fatto tutto! Così hai risparmiato 5 euro!"
