"""Unit tests for the local PDF supermarket flyer scraper."""

from spesa_mcp.flyers import parse_flyer_text_heuristic, parse_italian_date_range


def test_parse_italian_date_range():
    v_from, v_to = parse_italian_date_range("Dall’8 al 21 ottobre", default_year=2026)
    assert v_from == "2026-10-08"
    assert v_to == "2026-10-21"

    v_from2, v_to2 = parse_italian_date_range("Offerte valide dal 28 dicembre al 6 gennaio 2027")
    assert v_from2 == "2026-12-28"
    assert v_to2 == "2027-01-06"

    v_from3, v_to3 = parse_italian_date_range("Promozione dal 18/12 al 31/12/2026")
    assert v_from3 == "2026-12-18"
    assert v_to3 == "2026-12-31"


def test_parse_flyer_text_heuristic_extracts_coop_offers():
    sample = """
    Dall’8 al 21 ottobre
    € 18,90 al kg
    invece di € 25,90 al kg
    PECORINO FRESCO MURAVERA

    PASTA DI SEMOLA GAROFALO
    € 1,09
    invece di € 1,79
    RISPARMI € 0,70
    """
    offers = parse_flyer_text_heuristic(sample, store="Coop", valid_from="2026-10-08", valid_to="2026-10-21")
    assert len(offers) == 2

    pecorino = next(o for o in offers if "Pecorino" in o["product_name"])
    assert pecorino["store"] == "Coop"
    assert pecorino["promo_price"] == 18.90
    assert pecorino["regular_price"] == 25.90

    pasta = next(o for o in offers if "Pasta" in o["product_name"])
    assert pasta["promo_price"] == 1.09
    assert pasta["regular_price"] == 1.79
