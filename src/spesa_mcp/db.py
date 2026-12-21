"""SQLite persistence layer for habits, offers, shopping trips, and cart state."""

from __future__ import annotations

import os
import re
import sqlite3
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

DEFAULT_DB_PATH = Path(
    os.environ.get("SPESA_DB_PATH", Path.home() / ".local" / "share" / "spesa-mcp" / "spesa.db")
)

SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS habits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    canonical_name TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'generale',
    default_store TEXT NOT NULL DEFAULT 'Coop',
    avg_price REAL NOT NULL DEFAULT 0.0,
    purchase_count INTEGER NOT NULL DEFAULT 1,
    last_purchased TEXT
);

CREATE TABLE IF NOT EXISTS imported_receipts (
    receipt_id TEXT PRIMARY KEY,
    store TEXT NOT NULL,
    purchased_at TEXT,
    total_eur REAL,
    imported_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS offers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    store TEXT NOT NULL,
    product_name TEXT NOT NULL,
    canonical_name TEXT NOT NULL,
    promo_price REAL NOT NULL,
    regular_price REAL NOT NULL,
    valid_from TEXT,
    valid_to TEXT,
    source TEXT NOT NULL DEFAULT 'local',
    UNIQUE(store, canonical_name, valid_to)
);

CREATE TABLE IF NOT EXISTS trips (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL,
    finished_at TEXT,
    total_regular_eur REAL DEFAULT 0.0,
    total_paid_eur REAL DEFAULT 0.0,
    total_saved_eur REAL DEFAULT 0.0
);

CREATE TABLE IF NOT EXISTS list_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trip_id INTEGER NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
    canonical_name TEXT NOT NULL,
    display_name TEXT NOT NULL,
    quantity REAL NOT NULL DEFAULT 1.0,
    store TEXT NOT NULL DEFAULT 'Coop',
    regular_price REAL NOT NULL DEFAULT 0.0,
    promo_price REAL,
    in_cart INTEGER NOT NULL DEFAULT 0,
    checked_at TEXT,
    UNIQUE(trip_id, canonical_name)
);
"""


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def normalize_name(text: str) -> str:
    """Normalize Italian product names for reliable matching."""
    decomposed = unicodedata.normalize("NFKD", text.strip().lower())
    no_accents = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    cleaned = re.sub(r"[^a-z0-9\s]", " ", no_accents)
    return re.sub(r"\s+", " ", cleaned).strip()


def tokenize(text: str) -> set[str]:
    """Extract meaningful tokens (len >= 3) for fuzzy matching."""
    stopwords = {"con", "per", "del", "della", "dei", "degli", "delle", "alla", "alle", "bio", "fresco", "fresca"}
    return {t for t in normalize_name(text).split() if len(t) >= 3 and t not in stopwords}


class SpesaDB:
    """Thin, synchronous SQLite repository for spesa-mcp."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else DEFAULT_DB_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(SCHEMA_SQL)

    # --- Habits ---

    def upsert_habit(
        self,
        display_name: str,
        *,
        avg_price: float = 0.0,
        default_store: str = "Coop",
        category: str = "generale",
        increment: int = 1,
        purchased_at: str | None = None,
    ) -> dict:
        canonical = normalize_name(display_name)
        if not canonical:
            raise ValueError("Product name cannot be empty")
        ts = purchased_at or utc_now_iso()
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM habits WHERE canonical_name = ?", (canonical,)
            ).fetchone()
            if row is None:
                conn.execute(
                    """
                    INSERT INTO habits (canonical_name, display_name, category, default_store, avg_price, purchase_count, last_purchased)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (canonical, display_name.strip(), category, default_store, round(avg_price, 2), max(1, increment), ts),
                )
            else:
                old_count = row["purchase_count"]
                new_count = old_count + max(1, increment)
                if avg_price > 0 and row["avg_price"] > 0:
                    new_avg = (row["avg_price"] * old_count + avg_price * max(1, increment)) / new_count
                elif avg_price > 0:
                    new_avg = avg_price
                else:
                    new_avg = row["avg_price"]
                last_ts = max(row["last_purchased"] or "", ts)
                conn.execute(
                    """
                    UPDATE habits
                    SET avg_price = ?, purchase_count = ?, last_purchased = ?, default_store = ?
                    WHERE canonical_name = ?
                    """,
                    (round(new_avg, 2), new_count, last_ts, default_store or row["default_store"], canonical),
                )
            updated = conn.execute(
                "SELECT * FROM habits WHERE canonical_name = ?", (canonical,)
            ).fetchone()
            return dict(updated)

    def get_habit_by_name(self, display_name: str) -> dict | None:
        canonical = normalize_name(display_name)
        if not canonical:
            return None
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM habits WHERE canonical_name = ?", (canonical,)
            ).fetchone()
            return dict(row) if row else None

    def get_top_habits(self, limit: int = 10) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM habits
                ORDER BY purchase_count DESC, last_purchased DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    # --- Imported receipts ---

    def is_receipt_imported(self, receipt_id: str) -> bool:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM imported_receipts WHERE receipt_id = ?", (receipt_id,)
            ).fetchone()
            return row is not None

    def mark_receipt_imported(
        self, receipt_id: str, store: str, purchased_at: str | None, total_eur: float | None
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO imported_receipts (receipt_id, store, purchased_at, total_eur, imported_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (receipt_id, store, purchased_at, total_eur, utc_now_iso()),
            )

    # --- Offers ---

    def upsert_offer(
        self,
        *,
        store: str,
        product_name: str,
        promo_price: float,
        regular_price: float,
        valid_from: str | None = None,
        valid_to: str | None = None,
        source: str = "local",
    ) -> dict:
        canonical = normalize_name(product_name)
        if not canonical:
            raise ValueError("Offer product_name cannot be empty")
        if promo_price < 0 or regular_price < 0:
            raise ValueError("Prices must be non-negative")
        v_to = valid_to or ""
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO offers (store, product_name, canonical_name, promo_price, regular_price, valid_from, valid_to, source)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(store, canonical_name, valid_to) DO UPDATE SET
                    product_name = excluded.product_name,
                    promo_price = excluded.promo_price,
                    regular_price = excluded.regular_price,
                    valid_from = excluded.valid_from,
                    source = excluded.source
                """,
                (store.strip(), product_name.strip(), canonical, round(promo_price, 2), round(regular_price, 2), valid_from, v_to, source),
            )
            row = conn.execute(
                "SELECT * FROM offers WHERE store = ? AND canonical_name = ? AND valid_to = ?",
                (store.strip(), canonical, v_to),
            ).fetchone()
            return dict(row)

    def list_active_offers(self, on_date: str | None = None) -> list[dict]:
        """Return active offers; if on_date (YYYY-MM-DD) is given, filter by validity window."""
        with self.connect() as conn:
            if on_date:
                rows = conn.execute(
                    """
                    SELECT * FROM offers
                    WHERE (valid_from IS NULL OR valid_from = '' OR valid_from <= ?)
                      AND (valid_to IS NULL OR valid_to = '' OR valid_to >= ?)
                    ORDER BY store, product_name
                    """,
                    (on_date, on_date),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM offers ORDER BY store, product_name").fetchall()
            return [dict(r) for r in rows]

    def clear_offers(self, source: str | None = None) -> int:
        with self.connect() as conn:
            if source:
                cur = conn.execute("DELETE FROM offers WHERE source = ?", (source,))
            else:
                cur = conn.execute("DELETE FROM offers")
            return cur.rowcount

    # --- Trips & list items ---

    def get_active_trip(self) -> dict | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM trips WHERE status = 'active' ORDER BY id DESC LIMIT 1"
            ).fetchone()
            return dict(row) if row else None

    def create_trip(self, close_previous: bool = True) -> dict:
        with self.connect() as conn:
            if close_previous:
                conn.execute(
                    "UPDATE trips SET status = 'archived', finished_at = ? WHERE status = 'active'",
                    (utc_now_iso(),),
                )
            cur = conn.execute(
                "INSERT INTO trips (status, created_at) VALUES ('active', ?)",
                (utc_now_iso(),),
            )
            row = conn.execute("SELECT * FROM trips WHERE id = ?", (cur.lastrowid,)).fetchone()
            return dict(row)

    def upsert_list_item(
        self,
        trip_id: int,
        display_name: str,
        *,
        quantity: float = 1.0,
        store: str = "Coop",
        regular_price: float = 0.0,
        promo_price: float | None = None,
    ) -> dict:
        canonical = normalize_name(display_name)
        if not canonical:
            raise ValueError("Item name cannot be empty")
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO list_items (trip_id, canonical_name, display_name, quantity, store, regular_price, promo_price)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(trip_id, canonical_name) DO UPDATE SET
                    display_name = excluded.display_name,
                    quantity = excluded.quantity,
                    store = excluded.store,
                    regular_price = excluded.regular_price,
                    promo_price = excluded.promo_price
                """,
                (
                    trip_id,
                    canonical,
                    display_name.strip(),
                    quantity,
                    store.strip(),
                    round(regular_price, 2),
                    round(promo_price, 2) if promo_price is not None else None,
                ),
            )
            row = conn.execute(
                "SELECT * FROM list_items WHERE trip_id = ? AND canonical_name = ?",
                (trip_id, canonical),
            ).fetchone()
            return dict(row)

    def get_trip_items(self, trip_id: int, *, in_cart: bool | None = None, store: str | None = None) -> list[dict]:
        clauses = ["trip_id = ?"]
        params: list = [trip_id]
        if in_cart is not None:
            clauses.append("in_cart = ?")
            params.append(1 if in_cart else 0)
        if store is not None:
            clauses.append("LOWER(store) = LOWER(?)")
            params.append(store.strip())
        sql = f"SELECT * FROM list_items WHERE {' AND '.join(clauses)} ORDER BY store, id"
        with self.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [dict(r) for r in rows]

    def set_item_in_cart(self, item_id: int, in_cart: bool = True) -> dict:
        with self.connect() as conn:
            conn.execute(
                "UPDATE list_items SET in_cart = ?, checked_at = ? WHERE id = ?",
                (1 if in_cart else 0, utc_now_iso() if in_cart else None, item_id),
            )
            row = conn.execute("SELECT * FROM list_items WHERE id = ?", (item_id,)).fetchone()
            return dict(row)

    def finish_trip(self, trip_id: int, total_regular: float, total_paid: float, total_saved: float) -> dict:
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE trips
                SET status = 'completed',
                    finished_at = ?,
                    total_regular_eur = ?,
                    total_paid_eur = ?,
                    total_saved_eur = ?
                WHERE id = ?
                """,
                (utc_now_iso(), round(total_regular, 2), round(total_paid, 2), round(total_saved, 2), trip_id),
            )
            row = conn.execute("SELECT * FROM trips WHERE id = ?", (trip_id,)).fetchone()
            return dict(row)
