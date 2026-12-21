"""Unit tests for SPESA-3: Lidl Italia TXT receipt parser and idempotent import."""

from pathlib import Path

from spesa_mcp.db import SpesaDB
from spesa_mcp.receipts import import_lidl_txt_directory, parse_lidl_txt_receipt

SAMPLE_LIDL_TXT = """
      Lidl Italia S.r.l. a socio unico
          Store 0001

DESCRIZIONE              IVA  PREZZO(€)
KOMBUCHA LIM ZENZ        10%      11,94
Cad 1,99 Pz. 6
SANTA LUCIA RICOTTA       4%       1,29
UOVA ALL.TERRA"A"XL      10%       1,99
PAVESI PAVESINI          10%       2,29
Offerta Lidl Plus        10%      -0,60
SACCH.ORTOFR.BIOGRAD      4%       0,02
Cad 0,01 Pz. 2
ZUCCA BUTTERNUT           4%       3,18
  1,882 kg x 1,69  EUR/kg
TOTALE COMPLESSIVO                20,11
"""


def test_parse_lidl_txt_receipt(tmp_path: Path):
    receipt_file = tmp_path / "2026-09-21_99990000120260921000001.txt"
    receipt_file.write_text(SAMPLE_LIDL_TXT, encoding="utf-8")

    parsed = parse_lidl_txt_receipt(receipt_file)
    assert parsed["receipt_id"] == "lidl:99990000120260921000001"
    assert parsed["purchased_at"] == "2026-09-21"
    assert parsed["total_eur"] == 20.11

    names = [i["name"] for i in parsed["items"]]
    assert "Kombucha Lim Zenz" in names
    assert "Santa Lucia Ricotta" in names
    # Plastic bags and discount rows must not become standalone habits
    assert not any("Sacch" in n for n in names)
    assert not any("Offerta" in n for n in names)

    kombucha = next(i for i in parsed["items"] if i["name"] == "Kombucha Lim Zenz")
    assert kombucha["unit_price"] == 1.99
    assert kombucha["quantity"] == 6

    pavesini = next(i for i in parsed["items"] if i["name"] == "Pavesi Pavesini")
    assert pavesini["discount_eur"] == 0.60
    # Bag's 'Cad 0,01 Pz. 2' must NOT overwrite Pavesini's unit_price or quantity
    assert pavesini["unit_price"] == 2.29
    assert pavesini["quantity"] == 1


def test_idempotent_lidl_directory_import(tmp_path: Path):
    receipt_file = tmp_path / "2026-09-21_99990000120260921000001.txt"
    receipt_file.write_text(SAMPLE_LIDL_TXT, encoding="utf-8")

    db = SpesaDB(tmp_path / "spesa.db")
    first = import_lidl_txt_directory(db, tmp_path)
    assert first["imported_receipts"] == 1
    assert first["skipped_receipts"] == 0
    assert first["imported_items"] == 5

    second = import_lidl_txt_directory(db, tmp_path)
    assert second["imported_receipts"] == 0
    assert second["skipped_receipts"] == 1
    assert second["imported_items"] == 0

    habits = db.get_top_habits(limit=10)
    assert len(habits) == 5
    assert all(h["purchase_count"] == 1 for h in habits)


def test_import_missing_directory_raises(tmp_path: Path):
    import pytest

    db = SpesaDB(tmp_path / "spesa.db")
    with pytest.raises(FileNotFoundError):
        import_lidl_txt_directory(db, tmp_path / "does-not-exist")
