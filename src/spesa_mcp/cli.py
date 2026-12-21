"""CLI helper to import receipts, load offers, and replay the supermarket voice demo."""

from __future__ import annotations

import argparse
from pathlib import Path

from .db import DEFAULT_DB_PATH, SpesaDB
from .offers import load_offers_from_json
from .planner import ShoppingPlanner
from .receipts import import_lidl_txt_directory


def main() -> None:
    parser = argparse.ArgumentParser(prog="spesa-cli", description="Manage local spesa-mcp database.")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH, help="SQLite database path")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_lidl = sub.add_parser("import-lidl", help="Import Lidl .txt receipts directory")
    p_lidl.add_argument("directory", type=Path)

    p_off = sub.add_parser("load-offers", help="Load supermarket offers JSON")
    p_off.add_argument("json_path", type=Path)
    p_off.add_argument("--replace", action="store_true")

    sub.add_parser("demo", help="Run the full voice supermarket demo against sample data")

    args = parser.parse_args()
    db = SpesaDB(args.db)

    if args.cmd == "import-lidl":
        res = import_lidl_txt_directory(db, args.directory)
        print(res)
    elif args.cmd == "load-offers":
        count = load_offers_from_json(db, args.json_path, replace_source=args.replace)
        print(f"Loaded {count} offers.")
    elif args.cmd == "demo":
        sample_offers = Path(__file__).resolve().parents[2] / "data" / "sample_offers.json"
        if sample_offers.exists():
            load_offers_from_json(db, sample_offers, replace_source=True)
        for name, price, store in [
            ("Latte intero", 1.80, "Coop"),
            ("Pasta di semola", 1.90, "Coop"),
            ("Olio extravergine", 9.90, "Coop"),
            ("Uova allevate a terra", 2.80, "Lidl"),
            ("Ricotta fresca", 1.80, "Lidl"),
        ]:
            db.upsert_habit(name, avg_price=price, default_store=store, increment=4)

        planner = ShoppingPlanner(db)
        print("[1. Frigo vuoto -> 'Devo fare la spesa']")
        p = planner.plan_shopping_trip(on_date="2026-12-22")
        print("AI:", p["voice_response"])

        print("\n[2. Alla Coop -> 'Cosa dovevo comprare?']")
        r1 = planner.get_remaining_items(current_store="Coop")
        print("AI:", r1["voice_response"])

        print("\n[3. Alla Coop -> metto nel carrello olio, latte, pasta]")
        m1 = planner.mark_in_cart(["olio", "latte", "pasta"], current_store="Coop")
        print("AI:", m1["voice_response"])

        print("\n[4. Alla Lidl -> metto nel carrello uova e ricotta]")
        m2 = planner.mark_in_cart(["uova", "ricotta"], current_store="Lidl")
        print("AI:", m2["voice_response"])

        print("\n[5. Alla cassa -> chiudo la spesa]")
        fin = planner.finish_trip()
        print("AI:", fin["voice_response"])


if __name__ == "__main__":
    main()
