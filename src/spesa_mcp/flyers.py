"""Local PDF supermarket flyer scraper (Coop, Lidl, etc.) with optional local-LLM extraction."""

from __future__ import annotations

import json
import re
import subprocess
import urllib.request
from datetime import date
from pathlib import Path

from .db import SpesaDB

_IT_MONTHS = {
    "gennaio": 1,
    "febbraio": 2,
    "marzo": 3,
    "aprile": 4,
    "maggio": 5,
    "giugno": 6,
    "luglio": 7,
    "agosto": 8,
    "settembre": 9,
    "ottobre": 10,
    "novembre": 11,
    "dicembre": 12,
}

_DATE_RANGE_TEXT_RE = re.compile(
    r"dal(?:l['’])?\s*(\d{1,2})°?\s*(?:([a-zà]+)\s+)?al\s+(\d{1,2})°?\s+([a-zà]+)(?:\s+(\d{4}))?",
    re.IGNORECASE,
)
_DATE_RANGE_NUM_RE = re.compile(
    r"dal\s+(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\s+al\s+(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?",
    re.IGNORECASE,
)
_INVECE_DI_RE = re.compile(r"invece\s+di\s*€?\s*(\d+,\d{2})", re.IGNORECASE)
_RISPARMI_RE = re.compile(r"risparmi\s*€?\s*(\d+,\d{2})", re.IGNORECASE)
_PRICE_RE = re.compile(r"€\s*(\d+,\d{2})|(\d+,\d{2})\s*€")
_PCT_RE = re.compile(r"[-‐–]\s*(\d{1,2})\s*%")

_NOISE_LINE_RE = re.compile(
    r"^(invece\s+di|risparmi|max\s+\d+|per\s+carta|al\s+kg|al\s+litro|a\s+conf|origine|"
    r"offerte\s+valide|dal\s+\d|dall['’]\d|€|\d+,\d{2}|[-‐–]\s*\d+|%|in\s+esclusiva|"
    r"sfuse|classico|color|se\s+paghi|fino\s+al|ogni\s+\d)",
    re.IGNORECASE,
)


def _it_float(s: str) -> float:
    return float(s.replace(".", "").replace(",", ".").strip())


def parse_italian_date_range(text: str, *, default_year: int | None = None) -> tuple[str | None, str | None]:
    """Extract (valid_from, valid_to) ISO dates from Italian flyer header text."""
    year = default_year or date.today().year

    m = _DATE_RANGE_TEXT_RE.search(text)
    if m:
        d1 = int(m.group(1))
        m1_name = (m.group(2) or m.group(4)).lower()
        d2 = int(m.group(3))
        m2_name = m.group(4).lower()
        y2 = int(m.group(5)) if m.group(5) else year
        m1 = _IT_MONTHS.get(m1_name)
        m2 = _IT_MONTHS.get(m2_name)
        if m1 and m2:
            y1 = y2 - 1 if m1 > m2 else y2
            try:
                return date(y1, m1, d1).isoformat(), date(y2, m2, d2).isoformat()
            except ValueError:
                return None, None

    m_num = _DATE_RANGE_NUM_RE.search(text)
    if m_num:
        d1, mo1 = int(m_num.group(1)), int(m_num.group(2))
        d2, mo2 = int(m_num.group(4)), int(m_num.group(5))
        y2 = int(m_num.group(6)) if m_num.group(6) else year
        if y2 < 100:
            y2 += 2000
        y1 = int(m_num.group(3)) if m_num.group(3) else (y2 - 1 if mo1 > mo2 else y2)
        if y1 < 100:
            y1 += 2000
        try:
            return date(y1, mo1, d1).isoformat(), date(y2, mo2, d2).isoformat()
        except ValueError:
            return None, None

    return None, None


def extract_pdf_pages(pdf_path: Path | str, *, max_pages: int | None = None) -> list[str]:
    """Extract text per page from a PDF flyer using poppler's `pdftotext`."""
    path = Path(pdf_path)
    if not path.is_file():
        raise FileNotFoundError(f"Flyer PDF not found: {path}")

    cmd = ["pdftotext"]
    if max_pages is not None:
        cmd.extend(["-f", "1", "-l", str(max_pages)])
    cmd.extend([str(path), "-"])
    proc = subprocess.run(cmd, capture_output=True, text=True, check=True)
    pages = [p.strip() for p in proc.stdout.split("\x0c") if p.strip()]
    return pages


def _pick_product_name(before_lines: list[str], after_lines: list[str]) -> str | None:
    """Pick the closest product heading around an offer line, stopping at neighboring prices."""
    def clean_dir(lines: list[str]) -> list[str]:
        found: list[str] = []
        for raw in lines:
            line = re.sub(r"\s+", " ", raw).strip()
            if _INVECE_DI_RE.search(line) or _RISPARMI_RE.search(line):
                break
            if len(line) < 4 or len(line) > 70 or _NOISE_LINE_RE.match(line):
                continue
            if not re.search(r"[A-Za-zÀ-ÿ]{3,}", line):
                continue
            found.append(line)
            if len(found) >= 1:
                break
        return found

    # Prefer the heading right above the price; fall back to right below (Coop cover layout)
    above = clean_dir(list(reversed(before_lines)))
    if above:
        return above[0].title()
    below = clean_dir(after_lines)
    if below:
        return below[0].title()
    return None


def parse_flyer_text_heuristic(
    text: str,
    *,
    store: str,
    valid_from: str | None = None,
    valid_to: str | None = None,
) -> list[dict]:
    """Deterministic offline parser for Italian supermarket flyer text.

    Anchors on `invece di € X,XX` lines (present on Coop/Lidl/Conad flyers) and pairs them
    with nearby promo price or `RISPARMI € Y,YY` and product heading.
    """
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    offers: list[dict] = []
    seen: set[tuple[str, float]] = set()

    for idx, line in enumerate(lines):
        m_reg = _INVECE_DI_RE.search(line)
        if not m_reg:
            continue
        regular_price = _it_float(m_reg.group(1))
        if regular_price <= 0:
            continue

        promo_price: float | None = None
        # Check next 2 lines for "RISPARMI € X,XX"
        for nxt in lines[idx + 1 : idx + 3]:
            m_sav = _RISPARMI_RE.search(nxt)
            if m_sav:
                saved = _it_float(m_sav.group(1))
                if 0 < saved < regular_price:
                    promo_price = round(regular_price - saved, 2)
                    break

        # Otherwise look at preceding 4 lines for promo price lower than regular_price
        if promo_price is None:
            for prev in reversed(lines[max(0, idx - 4) : idx]):
                m_p = _PRICE_RE.search(prev) or re.match(r"^(\d+,\d{2})$", prev)
                if m_p:
                    val_str = next(g for g in m_p.groups() if g)
                    val = _it_float(val_str)
                    if 0 < val < regular_price:
                        promo_price = val
                        break

        # Fallback: percentage discount nearby
        if promo_price is None:
            nearby = " ".join(lines[max(0, idx - 5) : idx + 2])
            m_pct = _PCT_RE.search(nearby)
            if m_pct:
                pct = int(m_pct.group(1))
                if 5 <= pct <= 80:
                    promo_price = round(regular_price * (1.0 - pct / 100.0), 2)

        if promo_price is None or promo_price >= regular_price:
            continue

        # Product name sits immediately above or immediately below "invece di"
        before_lines = lines[max(0, idx - 4) : idx]
        after_lines = lines[idx + 1 : min(len(lines), idx + 4)]
        name = _pick_product_name(before_lines, after_lines)
        if not name:
            continue

        key = (name.lower(), promo_price)
        if key in seen:
            continue
        seen.add(key)

        offers.append(
            {
                "store": store,
                "product_name": name,
                "promo_price": promo_price,
                "regular_price": regular_price,
                "valid_from": valid_from,
                "valid_to": valid_to,
            }
        )

    return offers


def parse_flyer_text_with_llm(
    page_text: str,
    *,
    store: str,
    llm_url: str,
    model: str = "qwen4-35b-a3b",
    api_key: str | None = None,
    valid_from: str | None = None,
    valid_to: str | None = None,
    timeout_s: int = 45,
) -> list[dict]:
    """Use a local OpenAI-compatible LLM to extract clean JSON offers from a flyer page."""
    endpoint = llm_url.rstrip("/")
    if not endpoint.endswith("/chat/completions"):
        endpoint = endpoint.removesuffix("/v1") + "/v1/chat/completions"

    prompt = (
        f"Extract grocery promotional offers from this Italian supermarket flyer page ({store}). "
        "Return ONLY a JSON array of objects with keys: "
        '{"product_name": string, "promo_price": number, "regular_price": number}. '
        "Include only food/grocery items where both promo_price and regular_price are clear and promo_price < regular_price. "
        "No markdown, no commentary.\n\n"
        f"{page_text[:6000]}"
    )

    payload = json.dumps(
        {
            "model": model,
            "temperature": 0,
            "messages": [{"role": "user", "content": prompt}],
            "chat_template_kwargs": {"enable_thinking": False},
        }
    ).encode("utf-8")

    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    req = urllib.request.Request(endpoint, data=payload, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        body = json.loads(resp.read().decode("utf-8"))

    content = body["choices"][0]["message"]["content"].strip()
    # Strip optional markdown fences
    content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content, flags=re.IGNORECASE | re.DOTALL).strip()
    parsed = json.loads(content)
    if not isinstance(parsed, list):
        return []

    out: list[dict] = []
    for item in parsed:
        if not isinstance(item, dict):
            continue
        name = str(item.get("product_name") or "").strip()
        promo = item.get("promo_price")
        reg = item.get("regular_price")
        if not name or promo is None or reg is None:
            continue
        promo_f, reg_f = float(promo), float(reg)
        if promo_f <= 0 or reg_f <= promo_f:
            continue
        out.append(
            {
                "store": store,
                "product_name": name,
                "promo_price": round(promo_f, 2),
                "regular_price": round(reg_f, 2),
                "valid_from": valid_from,
                "valid_to": valid_to,
            }
        )
    return out


def import_flyer_pdf(
    db: SpesaDB,
    pdf_path: Path | str,
    *,
    store: str,
    llm_url: str | None = None,
    model: str = "qwen4-35b-a3b",
    api_key: str | None = None,
    max_pages: int | None = None,
    replace_source: bool = False,
) -> dict:
    """Extract promotional offers from a supermarket PDF flyer and load them into SQLite."""
    pages = extract_pdf_pages(pdf_path, max_pages=max_pages)
    if not pages:
        return {"pages": 0, "loaded_offers": 0, "valid_from": None, "valid_to": None}

    valid_from, valid_to = parse_italian_date_range("\n".join(pages[:2]))
    source_tag = f"flyer:{store.strip().lower()}"
    if replace_source:
        db.clear_offers(source=source_tag)

    extracted: list[dict] = []
    for page in pages:
        if llm_url:
            try:
                page_offers = parse_flyer_text_with_llm(
                    page,
                    store=store,
                    llm_url=llm_url,
                    model=model,
                    api_key=api_key,
                    valid_from=valid_from,
                    valid_to=valid_to,
                )
            except Exception:
                page_offers = parse_flyer_text_heuristic(
                    page, store=store, valid_from=valid_from, valid_to=valid_to
                )
        else:
            page_offers = parse_flyer_text_heuristic(
                page, store=store, valid_from=valid_from, valid_to=valid_to
            )
        extracted.extend(page_offers)

    loaded = 0
    for offer in extracted:
        db.upsert_offer(
            store=offer["store"],
            product_name=offer["product_name"],
            promo_price=offer["promo_price"],
            regular_price=offer["regular_price"],
            valid_from=offer["valid_from"],
            valid_to=offer["valid_to"],
            source=source_tag,
        )
        loaded += 1

    return {
        "pages": len(pages),
        "loaded_offers": loaded,
        "valid_from": valid_from,
        "valid_to": valid_to,
        "source": source_tag,
    }
