"""Shopping trip planner, cart check-off, multi-store routing, and voice-first formatter."""

from __future__ import annotations

from collections import defaultdict
from datetime import date
import re

from .db import SpesaDB, normalize_name, tokenize
from .offers import match_best_offer


def _word_contained(needle: str, haystack: str) -> bool:
    return bool(re.search(rf"(?:^|\s){re.escape(needle)}(?:\s|$)", haystack))


def _fmt_eur(amount: float) -> str:
    """Format EUR in natural Italian speech (e.g. '5 euro' or '5,40 euro')."""
    rounded = round(amount, 2)
    if rounded == int(rounded):
        return f"{int(rounded)} euro"
    return f"{rounded:.2f}".replace(".", ",") + " euro"


def _find_matching_item(query: str, items: list[dict]) -> dict | None:
    """Match a spoken item name against items in the current shopping list."""
    q_norm = normalize_name(query)
    q_tokens = tokenize(query)
    if not q_norm:
        return None

    for item in items:
        if item["canonical_name"] == q_norm:
            return item
    for item in items:
        if _word_contained(q_norm, item["canonical_name"]) or _word_contained(item["canonical_name"], q_norm):
            return item
    if q_tokens:
        best: tuple[float, dict] | None = None
        for item in items:
            i_tokens = tokenize(item["display_name"])
            if not i_tokens:
                continue
            overlap = len(q_tokens & i_tokens)
            if overlap > 0:
                score = overlap / min(len(q_tokens), len(i_tokens))
                if score >= 0.5 and (best is None or score > best[0]):
                    best = (score, item)
        if best is not None:
            return best[1]
    return None


class ShoppingPlanner:
    """High-level shopping assistant operations backed by SpesaDB."""

    def __init__(self, db: SpesaDB) -> None:
        self.db = db

    def plan_shopping_trip(
        self,
        *,
        items: list[str] | None = None,
        top_habits_limit: int = 6,
        on_date: str | None = None,
        default_store: str = "Coop",
    ) -> dict:
        """Create a new active shopping trip from usual habits + optional extra items,
        matching active supermarket offers and grouping items by best store.
        """
        effective_date = on_date or date.today().isoformat()
        offers = self.db.list_active_offers(on_date=effective_date)
        habits = self.db.get_top_habits(limit=top_habits_limit)

        seed_items: list[tuple[str, float, str]] = []
        seen: set[str] = set()

        for h in habits:
            norm = h["canonical_name"]
            if norm not in seen:
                seed_items.append((h["display_name"], float(h["avg_price"]), h["default_store"]))
                seen.add(norm)

        for extra in items or []:
            norm = normalize_name(extra)
            if norm and norm not in seen:
                h = self.db.get_habit_by_name(extra)
                seed_items.append(
                    (
                        extra.strip(),
                        float(h["avg_price"]) if h else 0.0,
                        h["default_store"] if h else default_store,
                    )
                )
                seen.add(norm)

        trip = self.db.create_trip(close_previous=True)
        planned_items: list[dict] = []
        promos_found: list[dict] = []

        for display_name, habit_price, base_store in seed_items:
            offer = match_best_offer(display_name, offers)
            if offer is not None:
                store = offer["store"]
                regular_price = float(offer["regular_price"])
                promo_price = float(offer["promo_price"])
                savings = round(max(0.0, regular_price - promo_price), 2)
                promos_found.append(
                    {
                        "item": display_name,
                        "store": store,
                        "promo_price": promo_price,
                        "regular_price": regular_price,
                        "savings_eur": savings,
                    }
                )
            else:
                store = base_store or default_store
                regular_price = habit_price
                promo_price = None

            saved_item = self.db.upsert_list_item(
                trip["id"],
                display_name,
                store=store,
                regular_price=regular_price,
                promo_price=promo_price,
            )
            planned_items.append(saved_item)

        by_store: dict[str, list[dict]] = defaultdict(list)
        for it in planned_items:
            by_store[it["store"]].append(it)

        estimated_savings = round(sum(p["savings_eur"] for p in promos_found), 2)

        # Build short, natural earpiece-ready spoken summary
        if not planned_items:
            voice = "Non ho ancora prodotti abituali o articoli in lista. Dimmi cosa vuoi comprare."
        else:
            names = ", ".join(it["display_name"] for it in planned_items)
            parts = [f"Di solito prendi {names}."]
            if promos_found:
                promo_by_store: dict[str, list[str]] = defaultdict(list)
                for p in promos_found:
                    promo_by_store[p["store"]].append(p["item"])
                promo_phrases = [
                    f"{', '.join(p_items)} da {st}" for st, p_items in promo_by_store.items()
                ]
                parts.append(
                    f"Oggi ci sono sconti su {'; '.join(promo_phrases)} (risparmio stimato: {_fmt_eur(estimated_savings)})."
                )
            voice = " ".join(parts)

        return {
            "trip_id": trip["id"],
            "items": planned_items,
            "by_store": dict(by_store),
            "promos": promos_found,
            "estimated_savings_eur": estimated_savings,
            "voice_response": voice,
        }

    def add_item(self, name: str, *, store: str | None = None, on_date: str | None = None) -> dict:
        """Add an item to the active trip (creating a trip if needed) and check offers."""
        trip = self.db.get_active_trip() or self.db.create_trip(close_previous=False)
        effective_date = on_date or date.today().isoformat()
        offers = self.db.list_active_offers(on_date=effective_date)
        if store:
            offers = [o for o in offers if o["store"].lower() == store.strip().lower()]
        offer = match_best_offer(name, offers)

        if offer is not None:
            chosen_store = store or offer["store"]
            regular_price = float(offer["regular_price"])
            promo_price = float(offer["promo_price"])
        else:
            chosen_store = store or "Coop"
            regular_price = 0.0
            promo_price = None

        item = self.db.upsert_list_item(
            trip["id"],
            name,
            store=chosen_store,
            regular_price=regular_price,
            promo_price=promo_price,
        )
        if offer is not None:
            savings = round(max(0.0, regular_price - promo_price), 2)
            voice = f"Aggiunto {item['display_name']} da {chosen_store} in offerta (risparmi {_fmt_eur(savings)})."
        else:
            voice = f"Aggiunto {item['display_name']} alla lista ({chosen_store})."

        return {"trip_id": trip["id"], "item": item, "voice_response": voice}

    def get_remaining_items(self, *, current_store: str | None = None) -> dict:
        """List remaining items not yet in cart, highlighting the current store and reminding other stores."""
        trip = self.db.get_active_trip()
        if trip is None:
            return {
                "trip_id": None,
                "remaining_here": [],
                "other_stores": {},
                "voice_response": "Non hai una spesa attiva. Dimmi 'devo fare la spesa' per iniziare.",
            }

        remaining = self.db.get_trip_items(trip["id"], in_cart=False)
        if not remaining:
            return {
                "trip_id": trip["id"],
                "remaining_here": [],
                "other_stores": {},
                "voice_response": "Hai già preso tutto! Puoi andare alla cassa.",
            }

        by_store: dict[str, list[dict]] = defaultdict(list)
        for it in remaining:
            by_store[it["store"]].append(it)

        if current_store:
            here_key = next((k for k in by_store if k.lower() == current_store.strip().lower()), None)
            remaining_here = by_store.pop(here_key, []) if here_key else []
            other_stores = dict(by_store)

            parts: list[str] = []
            if remaining_here:
                names = ", ".join(i["display_name"] for i in remaining_here)
                parts.append(f"Qui da {current_store} devi prendere: {names}.")
            else:
                parts.append(f"Qui da {current_store} hai finito.")

            if other_stores:
                reminders = [
                    f"da {st} per {', '.join(i['display_name'] for i in items)}"
                    for st, items in other_stores.items()
                ]
                parts.append(f"Ti ricordi che devi andare {'; '.join(reminders)}?")

            voice = " ".join(parts)
        else:
            remaining_here = remaining
            other_stores = {}
            store_chunks = [
                f"{st}: {', '.join(i['display_name'] for i in items)}"
                for st, items in by_store.items()
            ]
            voice = "Ti mancano " + "; ".join(store_chunks) + "."

        return {
            "trip_id": trip["id"],
            "remaining_here": remaining_here,
            "other_stores": other_stores,
            "voice_response": voice,
        }

    def mark_in_cart(self, item_names: list[str], *, current_store: str | None = None) -> dict:
        """Mark one or more items as placed in the cart (fuzzy matched against the active list)."""
        trip = self.db.get_active_trip()
        if trip is None:
            return {
                "trip_id": None,
                "checked": [],
                "not_found": item_names,
                "voice_response": "Non hai una spesa attiva.",
            }

        remaining = self.db.get_trip_items(trip["id"], in_cart=False)
        checked: list[dict] = []
        not_found: list[str] = []

        for name in item_names:
            match = _find_matching_item(name, remaining)
            if match is None:
                not_found.append(name)
            else:
                updated = self.db.set_item_in_cart(match["id"], in_cart=True)
                checked.append(updated)
                remaining = [r for r in remaining if r["id"] != match["id"]]

        # Compute next-step reminder for the earpiece
        still_left = self.db.get_trip_items(trip["id"], in_cart=False)
        parts: list[str] = []
        if checked:
            parts.append("Segnato: " + ", ".join(i["display_name"] for i in checked) + ".")
        if not_found:
            parts.append("Non trovati in lista: " + ", ".join(not_found) + ".")

        if not still_left:
            parts.append("Hai preso tutto, puoi andare alla cassa!")
        elif current_store:
            left_here = [i for i in still_left if i["store"].lower() == current_store.strip().lower()]
            left_other = [i for i in still_left if i["store"].lower() != current_store.strip().lower()]
            if left_here:
                parts.append(f"Qui mancano ancora: {', '.join(i['display_name'] for i in left_here)}.")
            elif left_other:
                by_st: dict[str, list[str]] = defaultdict(list)
                for i in left_other:
                    by_st[i["store"]].append(i["display_name"])
                rem = "; ".join(f"{st} ({', '.join(ns)})" for st, ns in by_st.items())
                parts.append(f"Qui hai finito! Ricordati di passare da {rem}.")

        return {
            "trip_id": trip["id"],
            "checked": checked,
            "not_found": not_found,
            "remaining_count": len(still_left),
            "voice_response": " ".join(parts),
        }

    def finish_trip(self) -> dict:
        """Close the active trip, compute exact EUR spent and saved on checked items, and update habits."""
        trip = self.db.get_active_trip()
        if trip is None:
            return {
                "trip_id": None,
                "total_regular_eur": 0.0,
                "total_paid_eur": 0.0,
                "total_saved_eur": 0.0,
                "voice_response": "Non c'è nessuna spesa attiva da chiudere.",
            }

        all_items = self.db.get_trip_items(trip["id"])
        checked_items = [i for i in all_items if i["in_cart"]]
        missed_items = [i for i in all_items if not i["in_cart"]]

        total_regular = 0.0
        total_paid = 0.0
        for item in checked_items:
            qty = float(item["quantity"] or 1.0)
            reg = float(item["regular_price"] or 0.0) * qty
            paid = float(item["promo_price"] if item["promo_price"] is not None else item["regular_price"] or 0.0) * qty
            total_regular += reg
            total_paid += paid
            self.db.upsert_habit(
                item["display_name"],
                avg_price=float(item["promo_price"] if item["promo_price"] is not None else item["regular_price"] or 0.0),
                default_store=item["store"],
                increment=1,
            )

        total_saved = round(max(0.0, total_regular - total_paid), 2)
        total_regular = round(total_regular, 2)
        total_paid = round(total_paid, 2)
        self.db.finish_trip(trip["id"], total_regular, total_paid, total_saved)

        if missed_items:
            missed_str = ", ".join(i["display_name"] for i in missed_items)
            voice = (
                f"Spesa chiusa! Hai risparmiato {_fmt_eur(total_saved)}. "
                f"Restano fuori dalla lista: {missed_str}."
            )
        else:
            voice = f"Hai fatto tutto! Così hai risparmiato {_fmt_eur(total_saved)}!"

        return {
            "trip_id": trip["id"],
            "items_bought": len(checked_items),
            "items_missed": [i["display_name"] for i in missed_items],
            "total_regular_eur": total_regular,
            "total_paid_eur": total_paid,
            "total_saved_eur": total_saved,
            "voice_response": voice,
        }
