"""Unit tests for SPESA-2: Coop/Lidl offers ingestion, fuzzy matching, and savings math."""

import json
from pathlib import Path

from spesa_mcp.db import SpesaDB
from spesa_mcp.offers import load_offers_from_json, match_best_offer
from spesa_mcp.planner import ShoppingPlanner


def test_load_offers_and_fuzzy_match(tmp_path: Path):
    offers_file = tmp_path / "offers.json"
    offers_file.write_text(
        json.dumps(
            {
                "offers": [
                    {
                        "store": "Coop",
                        "product_name": "Olio extravergine 1L",
                        "promo_price": 7.50,
                        "regular_price": 10.00,
                        "valid_from": "2026-12-18",
                        "valid_to": "2026-12-31",
                    },
                    {
                        "store": "Lidl",
                        "product_name": "Olio extravergine",
                        "promo_price": 7.00,
                        "regular_price": 10.00,
                        "valid_from": "2026-12-18",
                        "valid_to": "2026-12-31",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    db = SpesaDB(tmp_path / "spesa.db")
    loaded = load_offers_from_json(db, offers_file)
    assert loaded == 2

    active = db.list_active_offers(on_date="2026-12-22")
    best = match_best_offer("Olio extravergine", active)
    assert best is not None
    # Lidl saves 3.00 EUR vs Coop 2.50 EUR
    assert best["store"] == "Lidl"
    assert best["promo_price"] == 7.00


def test_expired_offers_are_excluded(tmp_path: Path):
    db = SpesaDB(tmp_path / "spesa.db")
    db.upsert_offer(
        store="Coop",
        product_name="Pasta",
        promo_price=0.80,
        regular_price=1.60,
        valid_from="2026-12-01",
        valid_to="2026-12-10",
    )
    assert db.list_active_offers(on_date="2026-12-22") == []


def test_multi_store_routing_and_savings_calculation(tmp_path: Path):
    db = SpesaDB(tmp_path / "spesa.db")
    db.upsert_habit("Olio extravergine", avg_price=9.90, default_store="Coop", increment=3)
    db.upsert_habit("Uova", avg_price=2.80, default_store="Coop", increment=3)
    db.upsert_offer(store="Coop", product_name="Olio extravergine", promo_price=7.40, regular_price=9.90)
    db.upsert_offer(store="Lidl", product_name="Uova", promo_price=1.80, regular_price=2.80)

    planner = ShoppingPlanner(db)
    plan = planner.plan_shopping_trip()
    assert plan["estimated_savings_eur"] == 3.50
    assert set(plan["by_store"].keys()) == {"Coop", "Lidl"}

    planner.mark_in_cart(["olio", "uova"])
    fin = planner.finish_trip()
    assert fin["total_regular_eur"] == 12.70
    assert fin["total_paid_eur"] == 9.20
    assert fin["total_saved_eur"] == 3.50


def test_add_item_with_explicit_store_does_not_apply_other_store_promo(tmp_path: Path):
    db = SpesaDB(tmp_path / "spesa.db")
    db.upsert_offer(store="Lidl", product_name="Uova", promo_price=1.50, regular_price=2.80)

    planner = ShoppingPlanner(db)
    res = planner.add_item("Uova", store="Coop")
    assert res["item"]["store"] == "Coop"
    assert res["item"]["promo_price"] is None


def test_word_boundary_and_exact_match_priority(tmp_path: Path):
    db = SpesaDB(tmp_path / "spesa.db")
    db.upsert_offer(store="Coop", product_name="Latte intero", promo_price=1.40, regular_price=1.90)
    db.upsert_offer(store="Lidl", product_name="Cioccolato al latte", promo_price=1.00, regular_price=3.00)

    active = db.list_active_offers()
    # "Tè" ("te") must NOT substring-match "Latte intero"
    assert match_best_offer("Tè", active) is None
    # Exact match "Latte intero" must beat weak partial token match "Cioccolato al latte"
    best = match_best_offer("Latte intero", active)
    assert best is not None
    assert best["product_name"] == "Latte intero"
