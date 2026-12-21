# spesa-mcp

Local-first **MCP server** for smart grocery shopping designed for voice wearables (**Manent** ring + earpiece), Hermes, or any MCP-compatible local AI assistant.

Zero cloud, zero subscription: everything runs locally on SQLite.

## What it does

1. **Learns your habits** from past receipts (supports real Lidl Italia `.txt` digital receipts, generic JSON receipts, and CSV).
2. **Extracts supermarket offers directly from PDF flyers** (Coop, Lidl, etc. via local `pdftotext` + heuristic or local-LLM parser) or local JSON feeds, and splits your list by best store.
3. **Guides you hands-free in the store**: tells you what to pick up where you are, reminds you what is waiting at the next store, checks off items as you drop them in the cart, and tells you how many euros you saved at checkout.

## Quick start

```bash
uv sync
uv run pytest
uv run spesa-cli demo
```

## MCP Tools

- `plan_shopping_trip(items?, top_habits_limit?, on_date?, default_store?)`
- `add_item(name, store?, on_date?)`
- `get_remaining_items(current_store?)`
- `mark_in_cart(item_names, current_store?)`
- `finish_trip()`
- `sync_offers(json_path, source?, replace_source?)`
- `import_flyer(pdf_path, store, llm_url?, model?, replace_source?)`
- `import_receipts(path, format?)`

Every tool returns structured data plus a concise `voice_response` ready for TTS / earpiece playback.

## Connecting to an MCP client (Manent / Hermes / Claude / Agy)

```json
{
  "mcpServers": {
    "spesa": {
      "command": "uv",
      "args": ["--directory", "/path/to/spesa-mcp", "run", "spesa-mcp"],
      "env": {
        "SPESA_DB_PATH": "/path/to/spesa.db"
      }
    }
  }
}
```
