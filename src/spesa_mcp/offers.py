"""Supermarket offers loader (local JSON + Prisy format) and fuzzy offer matcher."""

from __future__ import annotations

import json
import re
from pathlib import Path

from .db import SpesaDB, normalize_name, tokenize


def _word_contained(needle: str, haystack: str) -> bool:
    """True when needle appears in haystack on whole-word boundaries."""
    return bool(re.search(rf"(?:^|\s){re.escape(needle)}(?:\s|$)", haystack))


def load_offers_from_json(db: SpesaDB, json_path: Path | str, *, source: str = "local", replace_source: bool = False) -> int:
    """Load promotional offers from a local JSON file or Prisy export into SQLite.

    Supported formats:
    1. Simple list or {"offers": [...]} with keys:
       store, product_name (or name/product), promo_price (or price), regular_price (or original_price),
       valid_from, valid_to.
    2. Prisy-style export with nested store/retailer objects.
    """
    path = Path(json_path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(raw, dict):
        entries = raw.get("offers") or raw.get("items") or raw.get("products") or []
    elif isinstance(raw, list):
        entries = raw
    else:
        raise ValueError(f"Unsupported offers JSON structure in {path}")

    if replace_source:
        db.clear_offers(source=source)

    count = 0
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        store = entry.get("store") or entry.get("retailer") or entry.get("chain")
        if isinstance(store, dict):
            store = store.get("name") or store.get("title")
        product_name = entry.get("product_name") or entry.get("name") or entry.get("title") or entry.get("product")
        promo_price = entry.get("promo_price")
        if promo_price is None:
            promo_price = entry.get("price")
        regular_price = entry.get("regular_price")
        if regular_price is None:
            regular_price = entry.get("original_price") or entry.get("list_price") or promo_price

        if not store or not product_name or promo_price is None:
            continue

        db.upsert_offer(
            store=str(store),
            product_name=str(product_name),
            promo_price=float(promo_price),
            regular_price=float(regular_price),
            valid_from=entry.get("valid_from") or entry.get("startDate"),
            valid_to=entry.get("valid_to") or entry.get("endDate"),
            source=source,
        )
        count += 1
    return count


def match_best_offer(item_name: str, offers: list[dict]) -> dict | None:
    """Find the best promotional offer matching item_name.

    Matching rules:
    - Exact canonical match scores 1.0
    - Substring containment scores 0.85
    - Token overlap (Jaccard / recall) >= 0.5 scores proportionally
    Among valid matches, picks the highest savings (regular_price - promo_price),
    breaking ties by match quality then lowest promo_price.
    """
    target_norm = normalize_name(item_name)
    target_tokens = tokenize(item_name)
    if not target_norm:
        return None

    candidates: list[tuple[int, float, float, float, dict]] = []
    for offer in offers:
        offer_norm = offer["canonical_name"]
        score = 0.0
        if target_norm == offer_norm:
            score = 1.0
        elif _word_contained(target_norm, offer_norm) or _word_contained(offer_norm, target_norm):
            score = 0.85
        elif target_tokens:
            offer_tokens = tokenize(offer["product_name"])
            if offer_tokens:
                overlap = len(target_tokens & offer_tokens)
                recall = overlap / min(len(target_tokens), len(offer_tokens))
                if overlap >= 1 and recall >= 0.5:
                    score = 0.5 + 0.3 * recall

        if score > 0:
            # Prefer exact/strong matches over weak partial token matches, then highest EUR savings
            tier = 2 if score >= 0.85 else 1
            savings = max(0.0, float(offer["regular_price"]) - float(offer["promo_price"]))
            candidates.append((tier, savings, score, -float(offer["promo_price"]), offer))

    if not candidates:
        return None
    candidates.sort(key=lambda x: (x[0], x[1], x[2], x[3]), reverse=True)
    return candidates[0][4]
