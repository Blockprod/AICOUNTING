"""
Références de caractérisation (filet de sécurité — étape S0.4 du plan post-audit)
================================================================================
Fige les sorties ACTUELLES de la chaîne déterministe (sans LLM) :

    CSV -> parse_bank_csv -> classify_by_rules -> import_transactions
        -> balance, bilan, compte de résultat, FEC

⚠️ Ces références documentent le comportement actuel, y compris ses défauts
connus (TVA à 20 % sur toute classe 6/7, compte 607 par défaut, etc.). Ce ne
sont PAS des valeurs validées : leur rôle est de rendre visible, sous forme de
diff, tout changement de sortie. Une étape qui modifie volontairement une
sortie régénère les références dans le même commit et le justifie.

Régénération :  UPDATE_GOLDEN=1 python -m pytest tests/test_golden.py
"""

from __future__ import annotations

import json
import os
from decimal import Decimal
from pathlib import Path

import pytest

from app.main import parse_bank_csv
from app.services.accounting_engine import AccountingEngine
from app.services.classifier import classify_by_rules
from app.services.fec_generator import FECGenerator
from app.services.financial_statements import (
    generate_balance_sheet,
    generate_income_statement,
)

GOLDEN_DIR = Path(__file__).resolve().parent / "golden"
UPDATE = os.getenv("UPDATE_GOLDEN", "").strip() in ("1", "true", "yes")

# Relevé de test couvrant les cas relevés par l'audit (montants au format FR,
# séparateur « ; »). Les commentaires indiquent l'étape ou la décision concernée.
CSV_FIXTURE = "\n".join([
    "Date;Libellé;Débit;Crédit",
    "02/01/2025;APPORT EN CAPITAL;;5000,00",            # classe 1, sans TVA
    "05/01/2025;CB AMAZON MARKETPLACE;120,00;",          # 607 + TVA
    "06/01/2025;REMBOURSEMENT AMAZON;;45,00",            # avoir (D3)
    "10/01/2025;VIR CLIENT ACME FACTURE 12;;1200,00",    # produit
    "12/01/2025;PRESTATION NETTOYAGE BUREAUX;240,00;",   # 706 au débit (D9)
    "15/01/2025;PRLV URSSAF;900,00;",                    # 431 (D8)
    "16/01/2025;VIREMENT SALAIRE JANVIER;2100,00;",      # aucun compte -> 607 (S2.3)
    "20/01/2025;PRLV SEPA DGFIP IMPOTS TVA;300,00;",     # 635 + TVA (D9/D3)
    "25/01/2025;FRAIS BANCAIRES;12,50;",                 # 627 + TVA (D3)
    "28/01/2025;ACHAT MATERIEL INFORMATIQUE;1,234.56;",  # montant au format EN (S2.4)
    "31/13/2025;LIGNE A DATE INVALIDE;10,00;",           # supprimée en silence (S2.4)
    "31/01/2025;OPERATION MIXTE FACTURE;50,00;20,00",    # débit et crédit simultanés
    "",
])


def _jsonable(value):
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


def _dump(value) -> str:
    return json.dumps(_jsonable(value), ensure_ascii=False, indent=2, sort_keys=True) + "\n"


@pytest.fixture(scope="module")
def outputs() -> dict[str, object]:
    parse_warnings: list[str] = []
    parsed = parse_bank_csv(CSV_FIXTURE.encode("utf-8"), "golden.csv", parse_warnings)
    classified = []
    for tx in parsed:
        r = classify_by_rules(tx["libelle"], tx["montant"])
        classified.append({**tx, "compte_pcg": r["compte_pcg"], "confidence": r["confidence"]})

    engine = AccountingEngine()
    engine.import_transactions(classified)  # paramètres par défaut de l'API

    fec_text = FECGenerator(journal_code="BQ", journal_lib="Banque").generate(engine)
    return {
        "parsed": parsed,
        "parse_warnings": parse_warnings,
        "classified": [
            {k: t[k] for k in ("id", "libelle", "montant", "compte_pcg", "confidence")}
            for t in classified
        ],
        "entries": [
            {
                "numero": e.numero, "date": e.date, "piece": e.piece, "libelle": e.libelle,
                "lines": [[l.compte, l.sens, str(l.montant)] for l in e.lines],
            }
            for e in engine.entries
        ],
        "import_stats": engine.import_stats,
        "balance": engine.generate_balance(),
        "bilan": generate_balance_sheet(engine),
        "compte_resultat": generate_income_statement(engine),
        "fec": [line.split("\t") for line in fec_text.splitlines() if line != ""],
    }


NAMES = ["parsed", "parse_warnings", "classified", "entries", "import_stats", "balance",
         "bilan", "compte_resultat", "fec"]


@pytest.mark.parametrize("name", NAMES)
def test_golden(outputs, name):
    path = GOLDEN_DIR / f"{name}.json"
    actual = _dump(outputs[name])
    if UPDATE:
        GOLDEN_DIR.mkdir(exist_ok=True)
        path.write_text(actual, encoding="utf-8", newline="\n")
        pytest.skip(f"référence {path.name} régénérée")
    assert path.exists(), f"référence absente : lancer UPDATE_GOLDEN=1 ({path.name})"
    expected = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    assert actual == expected, (
        f"La sortie « {name} » a changé. Si c'est voulu, régénérer avec "
        f"UPDATE_GOLDEN=1 et justifier dans le commit."
    )
