from decimal import Decimal

import pytest

from app.extractor import (
    ExtractionError,
    normalize_extraction,
    parse_de_amount,
    parse_llm_json,
    parse_rate,
)


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("1.234,56", "1234.56"),
        ("85,00", "85.00"),
        ("1.234", "1234"),
        ("1234.56", "1234.56"),
        (119.0, "119.0"),
        (" 59,90 € ", "59.90"),
        ("", None),
        (None, None),
        ("keine Zahl", None),
    ],
)
def test_parse_de_amount(raw, expected):
    got = parse_de_amount(raw)
    assert (None if got is None else str(got)) == expected


def test_parse_rate():
    assert parse_rate("19 %") == 19.0
    assert parse_rate(0.19) == 19.0
    assert parse_rate(7) == 7.0
    assert parse_rate("7,5") == 7.5


def test_parse_llm_json_markdown_fence():
    obj = parse_llm_json('```json\n{"a": 1}\n```')
    assert obj == {"a": 1}


def test_parse_llm_json_embedded_text():
    obj = parse_llm_json('Hier ist das Ergebnis: {"vendor": "X"} fertig')
    assert obj["vendor"] == "X"


def test_parse_llm_json_fails():
    with pytest.raises(ExtractionError):
        parse_llm_json("kein json")


def test_normalize_derives_net_and_vat_from_gross_and_rate():
    out = normalize_extraction({"amount_gross": "119,00", "vat_rate": "19 %", "confidence": 97})
    assert out["amount_net"] == 100.0
    assert out["vat_amount"] == 19.0
    assert out["confidence"] == 0.97  # Prozent -> 0..1


def test_normalize_fixes_mismatch():
    out = normalize_extraction({"amount_gross": 100.0, "amount_net": 90.0, "vat_amount": 5.0, "vat_rate": 19})
    assert out["vat_amount"] == 10.0


def test_normalize_dates_and_types():
    out = normalize_extraction(
        {"doc_date": "03.11.2026", "due_date": "2026-11-17", "document_type": "RECHNUNG", "confidence": 1.4}
    )
    assert out["doc_date"] == "2026-11-03"
    assert out["due_date"] == "2026-11-17"
    assert out["document_type"] == "rechnung"
    assert out["confidence"] == 1.0
