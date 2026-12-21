"""MCP server exposing grocery planning, offers, and cart tools for Manent / local AI."""

from __future__ import annotations

import os
from pathlib import Path

from mcp.server.mcpserver import MCPServer

from .db import DEFAULT_DB_PATH, SpesaDB
from .flyers import import_flyer_pdf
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
        """CALL IMMEDIATELY without asking for confirmation whenever the user says they need to go grocery shopping
        (e.g. 'devo fare la spesa', 'vado a fare la spesa', 'prepara la lista della spesa').
        Automatically suggests their usual items from past receipts, checks active Coop/Lidl discounts,
        and returns `voice_response` to read aloud."""
        return planner.plan_shopping_trip(
            items=items,
            top_habits_limit=top_habits_limit,
            on_date=on_date,
            default_store=default_store,
        )

    @mcp.tool()
    def add_item(name: str, store: str | None = None, on_date: str | None = None) -> dict:
        """CALL IMMEDIATELY when the user asks to add a product to the shopping list ('aggiungi ... alla spesa')."""
        return planner.add_item(name, store=store, on_date=on_date)

    @mcp.tool()
    def get_remaining_items(current_store: str | None = None) -> dict:
        """CALL IMMEDIATELY when the user asks what they still need to buy ('cosa dovevo comprare?', 'cosa manca?').
        Pass `current_store` (e.g. 'Coop', 'Lidl') if the user mentions which supermarket they are in."""
        return planner.get_remaining_items(current_store=current_store)

    @mcp.tool()
    def mark_in_cart(item_names: list[str], current_store: str | None = None) -> dict:
        """CALL IMMEDIATELY when the user says they picked up or put items in the cart
        ('ho preso...', 'togli dalla lista...', 'messo nel carrello...')."""
        return planner.mark_in_cart(item_names, current_store=current_store)

    @mcp.tool()
    def finish_trip() -> dict:
        """CALL IMMEDIATELY when the user is at checkout or says they finished shopping
        ('sono alla cassa', 'ho finito la spesa', 'chiudi la spesa'). Returns exact EUR saved."""
        return planner.finish_trip()

    @mcp.tool()
    def sync_offers(json_path: str, source: str = "local", replace_source: bool = False) -> dict:
        """Load supermarket promotional offers from a local JSON file."""
        count = load_offers_from_json(db, json_path, source=source, replace_source=replace_source)
        return {
            "loaded_offers": count,
            "source": source,
            "voice_response": f"Caricate {count} offerte aggiornate.",
        }

    @mcp.tool()
    def import_flyer(
        pdf_path: str,
        store: str,
        llm_url: str | None = None,
        model: str = "qwen4-35b-a3b",
        replace_source: bool = True,
    ) -> dict:
        """Extract promotional offers directly from a local supermarket PDF flyer (Coop, Lidl, etc.)."""
        res = import_flyer_pdf(
            db,
            pdf_path,
            store=store,
            llm_url=llm_url,
            model=model,
            replace_source=replace_source,
        )
        res["voice_response"] = f"Estratte {res['loaded_offers']} offerte dal volantino {store}."
        return res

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
