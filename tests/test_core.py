"""Unit tests for SPESA-1: SQLite schema, habits, active trip, cart state, and MCP server tools."""

from pathlib import Path

from spesa_mcp.db import SpesaDB, normalize_name
from spesa_mcp.planner import ShoppingPlanner
from spesa_mcp.server import create_server


def test_normalize_name_strips_accents_and_punctuation():
    assert normalize_name("  Caffè macinato! ") == "caffe macinato"
    assert normalize_name("UOVA ALL.TERRA\"A\"XL") == "uova all terra a xl"


def test_habits_and_cart_lifecycle(tmp_path: Path):
    db = SpesaDB(tmp_path / "spesa.db")
    db.upsert_habit("Latte intero", avg_price=1.80, default_store="Coop", increment=3)
    db.upsert_habit("Pane integrale", avg_price=2.20, default_store="Coop", increment=2)

    planner = ShoppingPlanner(db)
    plan = planner.plan_shopping_trip(items=["Mele"])
    assert len(plan["items"]) == 3
    assert plan["trip_id"] is not None

    add_res = planner.add_item("Yogurt greco", store="Lidl")
    assert add_res["item"]["store"] == "Lidl"

    mark = planner.mark_in_cart(["latte", "pane", "inesistente"], current_store="Coop")
    assert len(mark["checked"]) == 2
    assert mark["not_found"] == ["inesistente"]
    assert mark["remaining_count"] == 2

    rem = planner.get_remaining_items(current_store="Coop")
    assert [i["display_name"] for i in rem["remaining_here"]] == ["Mele"]
    assert "Lidl" in rem["other_stores"]


def test_mcp_server_registers_all_tools(tmp_path: Path):
    import asyncio

    server = create_server(tmp_path / "mcp.db")
    tools = asyncio.run(server.list_tools())
    tool_names = {t.name for t in tools}
    expected = {
        "plan_shopping_trip",
        "add_item",
        "get_remaining_items",
        "mark_in_cart",
        "finish_trip",
        "sync_offers",
        "import_flyer",
        "import_receipts",
    }
    assert expected.issubset(tool_names)
