"""MCP server exposing grocery planning, offers, and cart tools for Manent / local AI."""

from __future__ import annotations

import os
from pathlib import Path

from mcp.server.mcpserver import MCPServer

from .db import DEFAULT_DB_PATH, SpesaDB
from .offers import load_offers_from_json
from .planner import ShoppingPlanner
from .receipts import import_generic_receipts_json, import_lidl_txt_directory


def create_server(db_path: Path | str | None = None) -> MCPServer:
    """Create and configure an MCPServer instance backed by db_path."""
    db = SpesaDB(db_path or DEFAULT_DB_PATH)
    planner = ShoppingPlanner(db)

    mcp = MCPServer(
        "spesa-mcp",
        instructions=(
            "Local-first grocery assistant for voice wearables (Manent ring + earpiece). "
            "Always read the `voice_response` field when speaking back to the user."
        ),
    )

    @mcp.tool()
    def plan_shopping_trip(
        items: list[str] | None = None,
        top_habits_limit: int = 6,
        on_date: str | None = None,
        default_store: str = "Coop",
    ) -> dict:
        """Start a new shopping trip from usual habits + optional extra items, matching active Coop/Lidl offers."""
        return planner.plan_shopping_trip(
            items=items,
            top_habits_limit=top_habits_limit,
            on_date=on_date,
            default_store=default_store,
        )

    @mcp.tool()
    def add_item(name: str, store: str | None = None, on_date: str | None = None) -> dict:
        """Add an item to the active shopping list and match active promotional offers."""
        return planner.add_item(name, store=store, on_date=on_date)

    @mcp.tool()
    def get_remaining_items(current_store: str | None = None) -> dict:
        """Return items still to buy, prioritizing current_store and reminding of items at other stores."""
        return planner.get_remaining_items(current_store=current_store)

    @mcp.tool()
    def mark_in_cart(item_names: list[str], current_store: str | None = None) -> dict:
        """Mark one or more items as placed in the shopping cart (fuzzy matched)."""
        return planner.mark_in_cart(item_names, current_store=current_store)

    @mcp.tool()
    def finish_trip() -> dict:
        """Close the shopping trip at checkout and return total EUR saved."""
        return planner.finish_trip()

    @mcp.tool()
    def sync_offers(json_path: str, source: str = "local", replace_source: bool = False) -> dict:
        """Load supermarket promotional offers from a local JSON or Prisy export file."""
        count = load_offers_from_json(db, json_path, source=source, replace_source=replace_source)
        return {
            "loaded_offers": count,
            "source": source,
            "voice_response": f"Caricate {count} offerte aggiornate.",
        }

    @mcp.tool()
    def import_receipts(path: str, format: str = "lidl_txt_dir") -> dict:
        """Import purchase history from Lidl TXT receipts directory or a generic JSON file."""
        if format == "lidl_txt_dir":
            res = import_lidl_txt_directory(db, path)
        elif format == "json":
            res = import_generic_receipts_json(db, path)
        else:
            raise ValueError(f"Unsupported format: {format}. Use 'lidl_txt_dir' or 'json'.")
        res["voice_response"] = (
            f"Importati {res['imported_receipts']} scontrini ({res['imported_items']} prodotti)."
        )
        return res

    return mcp


def main() -> None:
    transport = os.environ.get("SPESA_MCP_TRANSPORT", "stdio")
    server = create_server()
    if transport == "streamable-http":
        import uvicorn
        from mcp.server.transport_security import TransportSecuritySettings

        host = os.environ.get("SPESA_MCP_HOST", "127.0.0.1")
        port = int(os.environ.get("SPESA_MCP_PORT", "8765"))
        app = server.streamable_http_app(
            json_response=True,
            transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        )
        uvicorn.run(app, host=host, port=port)
    else:
        server.run(transport=transport)


if __name__ == "__main__":
    main()
