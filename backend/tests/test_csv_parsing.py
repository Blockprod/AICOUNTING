"""
Parsing CSV : montants et anomalies signalées (étape S2.4 du plan post-audit)
============================================================================
Avant S2.4 : « 1,234.56 » était lu 1,23456 et les lignes à date illisible
étaient supprimées sans que l'utilisateur le sache.
"""

from __future__ import annotations

import asyncio

import httpx
import pytest

import app.main as main
from app.main import (
    AMBIGUOUS_SEPARATOR,
    UNREADABLE_AMOUNT,
    _parse_amount,
    _parse_amount_detail,
    parse_bank_csv,
)


@pytest.mark.parametrize("raw,expected", [
    ("1 234,56", 1234.56),
    ("1234,56", 1234.56),
    ("1.234,56", 1234.56),
    ("1,234.56", 1234.56),        # format anglo-saxon : était lu 1.23456
    ("1 234.56", 1234.56),
    ("-45,00", -45.0),
    ("(12,30)", -12.30),
    ("12,30 €", 12.30),
    ("1.234.567", 1234567.0),     # milliers répétés : était lu 0
    ("", 0.0),
    (None, 0.0),
    (42, 42.0),
])
def test_parse_amount(raw, expected):
    assert _parse_amount(raw) == pytest.approx(expected)


@pytest.mark.parametrize("raw,expected", [("1.234", 1.234), ("1,234", 1.234)])
def test_separateur_ambigu_signale(raw, expected):
    amount, warning = _parse_amount_detail(raw)
    assert amount == pytest.approx(expected)       # comportement historique conservé
    assert warning == AMBIGUOUS_SEPARATOR


@pytest.mark.parametrize("raw", ["0,123", "12,30", "1 234,56"])
def test_pas_d_avertissement_sans_ambiguite(raw):
    assert _parse_amount_detail(raw)[1] is None


def test_montant_illisible_signale():
    assert _parse_amount_detail("12,3,4") == (0.0, UNREADABLE_AMOUNT)


CSV = "\n".join([
    "Date;Libellé;Débit;Crédit",
    "01/03/2025;CB AMAZON;120,00;",
    "31/13/2025;DATE INVALIDE;10,00;",
    "05/03/2025;ACHAT EN;1,234.56;",
    "06/03/2025;AMBIGU;1.234;",
    "",
])


def test_parse_bank_csv_remonte_les_anomalies():
    warnings: list[str] = []
    txs = parse_bank_csv(CSV.encode("utf-8"), "t.csv", warnings)
    assert [t["libelle"] for t in txs] == ["CB AMAZON", "ACHAT EN", "AMBIGU"]
    assert txs[1]["debit"] == pytest.approx(1234.56)
    assert any("Ligne 3" in w and "date illisible" in w and "31/13/2025" in w
               for w in warnings), warnings
    assert any("Ligne 5" in w and "ambigu" in w for w in warnings), warnings
    assert len(warnings) == 2


def test_parse_bank_csv_compatible_sans_liste():
    """L'appel historique à deux arguments reste valide."""
    assert len(parse_bank_csv(CSV.encode("utf-8"), "t.csv")) == 3


def test_upload_renvoie_les_avertissements(monkeypatch):
    monkeypatch.setattr(main, "API_TOKEN", "")

    async def _post():
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            return await ac.post(
                "/api/v1/upload-csv",
                files={"file": ("releve.csv", CSV.encode("utf-8"), "text/csv")},
            )

    r = asyncio.run(_post())
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["nb_transactions"] == 3
    assert len(body["warnings"]) == 2
