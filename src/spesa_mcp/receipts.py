"""Receipt parsers and idempotent habit importers (Lidl Italia TXT + generic JSON/CSV)."""

from __future__ import annotations

import csv
import json
import re
from pathlib import Path

from .db import SpesaDB

# Lines like: "SANTA LUCIA RICOTTA       4%       1,29"
_LIDL_ITEM_RE = re.compile(
    r"^(?P<desc>.+?)\s+(?P<iva>\d{1,2}%)\s+(?P<price>-?\d+,\d{2})\s*$"
)
# Lines like: "Cad 1,99 Pz. 6"
_LIDL_QTY_RE = re.compile(r"Cad\s+(?P<unit>\d+,\d{2})\s+Pz\.\s+(?P<qty>\d+)", re.IGNORECASE)
# Lines like: "1,882 kg x 1,69  EUR/kg"
_LIDL_WEIGHT_RE = re.compile(r"(?P<kg>\d+,\d+)\s*kg\s*x\s*(?P<unit>\d+,\d{2})", re.IGNORECASE)

_IGNORE_DESC_PREFIXES = (
    "offerta lidl plus",
    "sconto",
    "sacch.ortofr",
    "sacchetto",
    "shopper",
    "subtotale",
    "totale",
    "valore sconti",
    "di cui iva",
)


def _parse_it_float(val: str) -> float:
    return float(val.replace(".", "").replace(",", ".").strip())


def parse_lidl_txt_receipt(txt_path: Path | str) -> dict:
    """Parse a Lidl Italia digital receipt (.txt) into structured items.

    Extracts receipt_id and date from filename (e.g. 2026-09-21_18000605320260921311110.txt)
    when present, and parses every purchased product line with unit price and discounts.
    """
    path = Path(txt_path)
    stem = path.stem
    parts = stem.split("_", 1)
    purchased_at = parts[0] if len(parts) == 2 and re.match(r"^\d{4}-\d{2}-\d{2}$", parts[0]) else None
    receipt_id = parts[1] if len(parts) == 2 else stem

    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    items: list[dict] = []
    total_eur: float | None = None
    last_item_ignored = False

    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue

        if line.upper().startswith("TOTALE COMPLESSIVO"):
            m_tot = re.search(r"(\d+,\d{2})", line)
            if m_tot:
                total_eur = _parse_it_float(m_tot.group(1))
            continue

        # Multi-piece quantity line applies to previous non-ignored item only
        m_qty = _LIDL_QTY_RE.search(line)
        if m_qty:
            if items and not last_item_ignored:
                items[-1]["unit_price"] = _parse_it_float(m_qty.group("unit"))
                items[-1]["quantity"] = int(m_qty.group("qty"))
            continue

        # Weighted product line applies to previous non-ignored item only
        m_wt = _LIDL_WEIGHT_RE.search(line)
        if m_wt:
            if items and not last_item_ignored:
                items[-1]["unit_price"] = _parse_it_float(m_wt.group("unit"))
                items[-1]["quantity"] = _parse_it_float(m_wt.group("kg"))
            continue

        m_item = _LIDL_ITEM_RE.match(line)
        if not m_item:
            continue

        desc = m_item.group("desc").strip()
        price = _parse_it_float(m_item.group("price"))
        desc_lower = desc.lower()

        # Discount line adjusts the previous non-ignored item's effective discount
        if price < 0 or desc_lower.startswith("offerta lidl plus") or desc_lower.startswith("sconto"):
            if items and not last_item_ignored:
                items[-1]["discount_eur"] = round(items[-1].get("discount_eur", 0.0) + abs(price), 2)
            continue

        if any(desc_lower.startswith(pref) for pref in _IGNORE_DESC_PREFIXES):
            last_item_ignored = True
            continue

        last_item_ignored = False
        items.append(
            {
                "name": desc.title(),
                "line_total": price,
                "unit_price": price,
                "quantity": 1,
                "discount_eur": 0.0,
            }
        )

    return {
        "receipt_id": f"lidl:{receipt_id}",
        "store": "Lidl",
        "purchased_at": purchased_at,
        "total_eur": total_eur,
        "items": items,
    }


def import_lidl_txt_directory(db: SpesaDB, directory: Path | str) -> dict:
    """Idempotently import all Lidl .txt receipts from a directory into habits."""
    dir_path = Path(directory)
    if not dir_path.exists():
        raise FileNotFoundError(f"Receipts directory not found: {dir_path}")
    if not dir_path.is_dir():
        raise NotADirectoryError(f"Expected a directory of .txt receipts: {dir_path}")

    imported_receipts = 0
    skipped_receipts = 0
    imported_items = 0

    for txt_file in sorted(dir_path.glob("*.txt")):
        parsed = parse_lidl_txt_receipt(txt_file)
        if not parsed["items"]:
            skipped_receipts += 1
            continue
        if db.is_receipt_imported(parsed["receipt_id"]):
            skipped_receipts += 1
            continue

        for item in parsed["items"]:
            db.upsert_habit(
                item["name"],
                avg_price=item["unit_price"],
                default_store=parsed["store"],
                increment=1,
                purchased_at=parsed["purchased_at"],
            )
            imported_items += 1

        db.mark_receipt_imported(
            parsed["receipt_id"],
            parsed["store"],
            parsed["purchased_at"],
            parsed["total_eur"],
        )
        imported_receipts += 1

    return {
        "imported_receipts": imported_receipts,
        "skipped_receipts": skipped_receipts,
        "imported_items": imported_items,
    }


def import_generic_receipts_json(db: SpesaDB, json_path: Path | str) -> dict:
    """Idempotently import receipts from a generic JSON file.

    Expected format: list of {"receipt_id", "store", "purchased_at", "total_eur", "items": [{"name", "price"}]}
    """
    raw = json.loads(Path(json_path).read_text(encoding="utf-8"))
    receipts = raw if isinstance(raw, list) else raw.get("receipts", [])
    imported_receipts = 0
    skipped_receipts = 0
    imported_items = 0

    for rec in receipts:
        rid = str(rec.get("receipt_id") or "")
        if not rid:
            continue
        if db.is_receipt_imported(rid):
            skipped_receipts += 1
            continue
        store = str(rec.get("store") or "Coop")
        purchased_at = rec.get("purchased_at")
        for item in rec.get("items", []):
            name = item.get("name")
            if not name:
                continue
            price = float(item.get("price") or item.get("unit_price") or 0.0)
            db.upsert_habit(
                str(name),
                avg_price=price,
                default_store=store,
                increment=1,
                purchased_at=purchased_at,
            )
            imported_items += 1
        db.mark_receipt_imported(rid, store, purchased_at, rec.get("total_eur"))
        imported_receipts += 1

    return {
        "imported_receipts": imported_receipts,
        "skipped_receipts": skipped_receipts,
        "imported_items": imported_items,
    }


def import_generic_habits_csv(db: SpesaDB, csv_path: Path | str) -> int:
    """Import baseline habits from a CSV with columns: name,avg_price,default_store,purchase_count."""
    count = 0
    with Path(csv_path).open(encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            name = (row.get("name") or "").strip()
            if not name:
                continue
            db.upsert_habit(
                name,
                avg_price=float(row.get("avg_price") or 0.0),
                default_store=(row.get("default_store") or "Coop").strip(),
                increment=int(row.get("purchase_count") or 1),
            )
            count += 1
    return count
