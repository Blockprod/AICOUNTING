"""
Tests du service de classification PCG (AICOUNTING)
====================================================
Exécute les tests SANS nécessiter un serveur Ollama réel : le LLMClient est
mocké. 10 libellés bancaires français réels sont utilisés avec leurs comptes
PCG attendus, et le format de sortie est vérifié strictement.

Lancement :
    cd backend && python -m pytest tests/test_classifier.py -v
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

# Rendre le package "app" importable (backend/ à la racine sys.path)
BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from app.services.classifier import TransactionClassifier  # noqa: E402
from app.llm_client import LLMClient  # noqa: E402
from app.main import parse_bank_csv  # noqa: E402


# ---------------------------------------------------------------------------
# 10 libellés bancaires français RÉELS + compte PCG attendu
# ---------------------------------------------------------------------------
REAL_FRENCH_LABELS: list[dict] = [
    {"libelle": "CB AMAZON MARKETPLACE 12/03", "expected": "607"},
    {"libelle": "VIR URSSAF COTISATIONS SOCIALES MENSUELLES", "expected": "431"},
    {"libelle": "PRELEVEMENT EDF ENTREPRISE SA", "expected": "6061"},
    {"libelle": "PRELEVEMENT MAIF ASSURANCE PRO", "expected": "616"},
    {"libelle": "COMMISSION BANQUE POP TENUE DE COMPTE", "expected": "627"},
    {"libelle": "AGIOS INTERETS DEBITEURS DECOUVERT", "expected": "661"},
    {"libelle": "VIR SALAIRES NET MASSE PAIE 032026", "expected": "421"},
    {"libelle": "CB UBER TRIP PARIS BUSINESS", "expected": "619"},
    {"libelle": "CB LA POSTE COLISSIMO EXPEDITION", "expected": "626"},
    {"libelle": "VIREMENT RECU CLIENT DUPONT FACTURE F2026-045", "expected": "706"},
]

REQUIRED_KEYS = {"compte_pcg", "confidence", "explication"}
OUTPUT_KEYS = REQUIRED_KEYS | {"statut", "libelle_compte", "modele_utilise"}


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------
class MockLLM:
    """
    Faux LLMClient : renvoie le compte PCG attendu pour les libellés connus.
    - confidence élevée (0.95) pour les libellés 'évidents'
    - confiance faible (0.60) pour simuler un needs_review
    - imite l'API publique de LLMClient.classify_transaction
    """

    fast_model = "mock-fast"
    complex_model = "mock-complex"
    host = "http://mock:11434"

    def __init__(self, mapping: dict[str, str], low_confidence_labels: set[str] | None = None):
        self.mapping = {k.upper(): v for k, v in mapping.items()}
        self.low = {l.upper() for l in (low_confidence_labels or set())}
        self.calls = 0

    def health_check(self) -> bool:
        return True

    def classify_transaction(self, libelle: str, date: str = "", montant: float = 0.0, min_confidence: float = 0.0):
        self.calls += 1
        key = " ".join(libelle.upper().split())
        compte = self.mapping.get(key, "")
        if not compte:
            # Libellé inconnu du mock -> non classifiable (comme le vrai fallback)
            return {"compte_pcg": "", "libelle_compte": "", "confidence": 0.0,
                    "explication": "Libellé non reconnu par le mock.", "modele_utilise": "aucun"}
        conf = 0.60 if key in self.low else 0.95
        return {
            "compte_pcg": compte,
            "libelle_compte": f"Compte PCG {compte}",
            "confidence": conf,
            "explication": f"Classification simulée vers {compte}.",
            "modele_utilise": self.fast_model,
        }


@pytest.fixture()
def classifier() -> TransactionClassifier:
    mapping = {t["libelle"]: t["expected"] for t in REAL_FRENCH_LABELS}
    mock = MockLLM(mapping, low_confidence_labels={"CB UBER TRIP PARIS BUSINESS"})
    clf = TransactionClassifier(llm=mock, confidence_threshold=0.90)
    return clf


def _tx(i: int, libelle: str, montant: float = -100.0) -> dict:
    return {
        "id": i,
        "date": "2026-03-15",
        "libelle": libelle,
        "debit": abs(montant) if montant < 0 else 0.0,
        "credit": montant if montant > 0 else 0.0,
        "montant": montant,
    }


# ---------------------------------------------------------------------------
# Tests de format de sortie
# ---------------------------------------------------------------------------
def test_sortie_contient_les_cles_obligatoires(classifier):
    """classify_transaction doit retourner compte_pcg, confidence, explication."""
    res = classifier.llm.classify_transaction(REAL_FRENCH_LABELS[0]["libelle"])
    assert REQUIRED_KEYS.issubset(res.keys()), f"Clés manquantes : {REQUIRED_KEYS - res.keys()}"
    assert isinstance(res["compte_pcg"], str)
    assert isinstance(res["confidence"], float)
    assert isinstance(res["explication"], str)


def test_format_enrichi_par_service(classifier):
    """Le service ajoute statut / libelle_compte / modele_utilise."""
    result = classifier.classify_one(_tx(1, REAL_FRENCH_LABELS[0]["libelle"]))
    assert OUTPUT_KEYS.issubset(result.keys())
    assert result["statut"] in ("auto_validated", "needs_review")
    assert 0.0 <= result["confidence"] <= 1.0


# ---------------------------------------------------------------------------
# Tests des 10 libellés réels
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("case", REAL_FRENCH_LABELS, ids=[c["expected"] for c in REAL_FRENCH_LABELS])
def test_classification_des_10_libelles_reels(classifier, case):
    """Chaque libellé bancaire réel est classifié vers son compte PCG attendu."""
    result = classifier.classify_one(_tx(1, case["libelle"]))

    assert result["compte_pcg"] == case["expected"], (
        f"'{case['libelle']}' -> attendu {case['expected']}, obtenu '{result['compte_pcg']}'"
    )
    # Le compte PCG doit être numérique (3-4 chiffres) et dans les classes 1-7
    assert result["compte_pcg"].isdigit() and 2 <= len(result["compte_pcg"]) <= 4
    assert result["compte_pcg"][0] in "1234567"
    assert result["explication"], "L'explication ne doit pas être vide"


def test_liste_complete_retournee(classifier):
    """classify_transactions retourne la liste complète, dans l'ordre."""
    txs = [_tx(i + 1, c["libelle"]) for i, c in enumerate(REAL_FRENCH_LABELS)]
    results = classifier.classify_transactions(txs)

    assert len(results) == 10
    assert [r["id"] for r in results] == [t["id"] for t in txs]
    for r, c in zip(results, REAL_FRENCH_LABELS):
        assert r["compte_pcg"] == c["expected"]


# ---------------------------------------------------------------------------
# Tests du seuil de confiance (needs_review)
# ---------------------------------------------------------------------------
def test_needs_review_sous_seuil(classifier):
    """Confiance 0.60 < seuil 0.90 -> statut needs_review."""
    result = classifier.classify_one(_tx(1, "CB UBER TRIP PARIS BUSINESS"))
    assert result["confidence"] == pytest.approx(0.60)
    assert result["statut"] == "needs_review"


def test_auto_validate_au_dessus_seuil(classifier):
    """Confiance 0.95 >= seuil 0.90 -> statut auto_validated."""
    result = classifier.classify_one(_tx(1, "VIR URSSAF COTISATIONS SOCIALES MENSUELLES"))
    assert result["confidence"] >= 0.90
    assert result["statut"] == "auto_validated"


def test_libelle_inconnu_marque_review(classifier):
    """Un libellé non classifiable (confidence 0) doit être needs_review, sans exception."""
    result = classifier.classify_one(_tx(1, "VIR XZY123 INCONNU ???"))
    assert result["statut"] == "needs_review"
    assert result["confidence"] == 0.0


def test_resume_validation(classifier):
    """Le résumé auto_validated / needs_review est cohérent sur le lot complet."""
    txs = [_tx(i + 1, c["libelle"]) for i, c in enumerate(REAL_FRENCH_LABELS)]
    results = classifier.classify_transactions(txs)
    auto = sum(1 for r in results if r["statut"] == "auto_validated")
    review = sum(1 for r in results if r["statut"] == "needs_review")
    assert auto + review == 10
    assert review >= 1  # le mock place UBER sous le seuil


# ---------------------------------------------------------------------------
# Tests parsing CSV (intégration avec main.parse_bank_csv)
# ---------------------------------------------------------------------------
CSV_SAMPLE = """Date;Libellé;Débit;Crédit
12/03/2026;CB AMAZON MARKETPLACE 12/03;59,99;0,00
15/03/2026;VIR URSSAF COTISATIONS SOCIALES MENSUELLES;1 250,45;0,00
20/03/2026;VIREMENT RECU CLIENT DUPONT FACTURE F2026-045;0,00;2 400,00
""".encode("utf-8")


def test_parse_csv_utf8_fr():
    """CSV UTF-8 délimiteur ';' avec montants format français."""
    txs = parse_bank_csv(CSV_SAMPLE, "test.csv")
    assert len(txs) == 3
    assert txs[0]["libelle"] == "CB AMAZON MARKETPLACE 12/03"
    assert txs[0]["debit"] == pytest.approx(59.99)
    assert txs[1]["debit"] == pytest.approx(1250.45)   # espace millier + virgule décimale
    assert txs[2]["credit"] == pytest.approx(2400.00)
    assert txs[2]["montant"] == pytest.approx(2400.00)
    assert txs[0]["date"] == "2026-03-12"


def test_parse_csv_colonnes_manquantes():
    with pytest.raises(ValueError, match="Colonnes manquantes"):
        parse_bank_csv(b"Date;Montant\n01/01/2026;10", "bad.csv")


def test_pipeline_end_to_end_mocked(classifier):
    """Pipeline complet : parse CSV -> classification -> statuts."""
    txs = parse_bank_csv(CSV_SAMPLE, "test.csv")
    results = classifier.classify_transactions(txs)
    assert len(results) == 3
    assert results[0]["compte_pcg"] == "607"
    assert results[1]["compte_pcg"] == "431"
    assert results[2]["compte_pcg"] == "706"
    assert results[2]["statut"] in ("auto_validated", "needs_review")
    assert all(r["statut"] in ("auto_validated", "needs_review") for r in results)


# ---------------------------------------------------------------------------
# Tests unitaires LLMClient (parsing/sanitisation, sans réseau)
# ---------------------------------------------------------------------------
def test_extract_json_brut():
    assert LLMClient._extract_json('{"compte_pcg": "607", "confidence": 0.9}')["compte_pcg"] == "607"


def test_extract_json_markdown():
    text = 'Voici :\n```json\n{"compte_pcg": "431", "confidence": 0.95, "explication": "URSSAF"}\n```'
    data = LLMClient._extract_json(text)
    assert data is not None and data["compte_pcg"] == "431"


def test_sanitize_result_normalise():
    res = LLMClient._sanitize_result({"compte_pcg": "Compte 6061", "confidence": 1.7, "explication": ""})
    assert res["compte_pcg"] == "6061"
    assert res["confidence"] == 1.0          # clampé
    assert res["explication"]                 # remplacé par défaut non vide


def test_sanitize_result_compte_vide_zero_conf():
    res = LLMClient._sanitize_result({"compte_pcg": "", "confidence": 0.9, "explication": "x"})
    assert res["confidence"] == 0.0
