"""
Invariants comptables (filet de sécurité — étape S0.3 du plan post-audit)
=========================================================================
Ces tests ne dépendent NI de la logique TVA d'``import_transactions`` NI du
format du FEC (décisions D3 / D4 en attente) : les écritures sont posées à la
main via ``add_lines`` et le FEC est lu par nom de colonne.

Les invariants encore violés par le code actuel sont marqués
``xfail(strict=True)`` avec l'étape du plan qui doit les corriger : dès que la
correction est faite, le test passe et le marqueur doit être retiré (strict).
"""

from __future__ import annotations

import re
from decimal import Decimal

import pytest

from app.services.accounting_engine import AccountingEngine, Line
from app.services.fec_generator import FECGenerator
from app.services.financial_statements import (
    generate_balance_sheet,
    generate_income_statement,
)

D = Decimal


def _engine(entries: list[tuple[str, list[tuple[str, str, str]]]]) -> AccountingEngine:
    """Construit un moteur à partir de [(date, [(compte, sens, montant), ...]), ...]."""
    eng = AccountingEngine()
    for date, lines in entries:
        eng.add_lines(
            [Line(compte=c, libelle=f"{c} {s}", montant=D(m), sens=s) for c, s, m in lines],
            date=date,
            libelle="Écriture de test",
        )
    return eng


# ---------------------------------------------------------------------------
# Scénarios (repris de l'audit), avec les valeurs comptables ATTENDUES
# ---------------------------------------------------------------------------
# Vente 1 000 HT + TVA 200 ; achat 500 HT + TVA 100.
# Sans écriture de liquidation de la TVA (hors périmètre, décision D3), les
# comptes 44566 (débiteur) et 44571 (créditeur) ne se compensent pas :
# actif = banque 600 + TVA déductible 100 = 700 ;
# passif = résultat 500 + TVA collectée 200 = 700.
VENTE_ACHAT = {
    "entries": [
        ("2025-03-01", [("512", "D", "1200"), ("706", "C", "1000"), ("44571", "C", "200")]),
        ("2025-03-02", [("607", "D", "500"), ("44566", "D", "100"), ("512", "C", "600")]),
    ],
    "resultat": D("500.00"),
    "total_bilan": D("700.00"),
}

# Vente 1 000 ; IS 150 (695/444) ; RRR obtenus 50 (609) ; immobilisation 1 200
# amortie de 400 ; banque à découvert de 200.
# Résultat attendu : 1000 - 150 + 50 - 400 = 500.
# Actif : immobilisation nette 800 + fournisseur débiteur 50 = 850.
# Passif : résultat 500 + dette d'IS 150 + concours bancaire 200 = 850.
IS_RRR_IMMO = {
    "entries": [
        ("2025-01-01", [("512", "D", "1000"), ("706", "C", "1000")]),
        ("2025-02-01", [("2183", "D", "1200"), ("512", "C", "1200")]),
        ("2025-12-31", [("695", "D", "150"), ("444", "C", "150")]),
        ("2025-12-31", [("401", "D", "50"), ("609", "C", "50")]),
        ("2025-12-31", [("6811", "D", "400"), ("28183", "C", "400")]),
    ],
    "resultat": D("500.00"),
    "total_bilan": D("850.00"),
}

# Apport en capital 2 000 ; immobilisation 1 200 amortie de 400.
# Actif : immobilisation nette 800 + banque 800 = 1 600.
# Passif : capital 2 000 + résultat (perte) -400 = 1 600.
CAPITAL_IMMO = {
    "entries": [
        ("2025-01-01", [("512", "D", "2000"), ("101", "C", "2000")]),
        ("2025-02-01", [("2183", "D", "1200"), ("512", "C", "1200")]),
        ("2025-12-31", [("6811", "D", "400"), ("28183", "C", "400")]),
    ],
    "resultat": D("-400.00"),
    "total_bilan": D("1600.00"),
}

# Cas simple sans tiers ni compte correcteur : déjà correct aujourd'hui.
CAPITAL_ACHAT = {
    "entries": [
        ("2025-01-01", [("512", "D", "5000"), ("101", "C", "5000")]),
        ("2025-03-01", [("607", "D", "300"), ("512", "C", "300")]),
    ],
    "resultat": D("-300.00"),
    "total_bilan": D("4700.00"),
}

ALL = {
    "vente_achat": VENTE_ACHAT,
    "is_rrr_immo": IS_RRR_IMMO,
    "capital_immo": CAPITAL_IMMO,
    "capital_achat": CAPITAL_ACHAT,
}


def _xfail(step: str, why: str):
    return pytest.mark.xfail(strict=True, reason=f"{step} — {why}")


def _class_67_result(eng: AccountingEngine) -> Decimal:
    """Résultat de référence : -Σ soldes naturels des classes 6 et 7."""
    return -sum(
        (s for c, s in eng.account_balances().items() if c[0] in "67"), D("0.00")
    )


# ---------------------------------------------------------------------------
# 1. Partie double (déjà garanti par le moteur)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("name", list(ALL))
def test_ecritures_et_balance_equilibrees(name):
    eng = _engine(ALL[name]["entries"])
    assert all(e.is_balanced() for e in eng.entries)
    bal = eng.generate_balance()
    assert bal["balanced"] is True
    assert bal["total_debit"] == bal["total_credit"]


@pytest.mark.parametrize("name", list(ALL))
def test_resultat_de_reference(name):
    """Le résultat attendu des scénarios = -Σ soldes des classes 6/7."""
    eng = _engine(ALL[name]["entries"])
    assert _class_67_result(eng) == ALL[name]["resultat"]


# ---------------------------------------------------------------------------
# 2. Résultat unique : compte de résultat = bilan = -Σ classes 6/7
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("name", list(ALL))
def test_resultat_unique(name):
    eng = _engine(ALL[name]["entries"])
    cr = generate_income_statement(eng)
    bilan = generate_balance_sheet(eng)
    attendu = ALL[name]["resultat"]
    assert D(cr["resultat"]) == attendu
    assert D(bilan["resultat_net"]) == attendu


@pytest.mark.parametrize("name", list(ALL))
def test_sig_aboutissent_au_resultat_net(name):
    """S4.4 : la cascade des SIG reprend chaque compte 6/7 une seule fois."""
    cr = generate_income_statement(_engine(ALL[name]["entries"]))
    assert D(cr["sig_detaillee"]["resultat_net"]) == ALL[name]["resultat"]


def test_sig_cascade_standard():
    """Valeurs attendues des SIG sur un jeu couvrant chaque niveau."""
    eng = _engine([
        ("2025-01-10", [("512", "D", "1000"), ("707", "C", "1000")]),   # ventes marchandises
        ("2025-01-11", [("607", "D", "600"), ("512", "C", "600")]),     # achats marchandises
        ("2025-01-12", [("512", "D", "3000"), ("706", "C", "3000")]),   # prestations
        ("2025-01-13", [("6061", "D", "200"), ("512", "C", "200")]),    # consommation tiers
        ("2025-01-14", [("622", "D", "300"), ("512", "C", "300")]),     # honoraires
        ("2025-01-15", [("512", "D", "100"), ("74", "C", "100")]),      # subvention
        ("2025-01-16", [("635", "D", "50"), ("512", "C", "50")]),       # impôts et taxes
        ("2025-01-17", [("641", "D", "1000"), ("512", "C", "1000")]),   # personnel
        ("2025-12-31", [("6811", "D", "400"), ("28183", "C", "400")]),  # dotation
        ("2025-03-01", [("661", "D", "30"), ("512", "C", "30")]),       # intérêts
        ("2025-03-02", [("512", "D", "20"), ("768", "C", "20")]),       # produits financiers
        ("2025-04-01", [("671", "D", "10"), ("512", "C", "10")]),       # pénalité
        ("2025-12-31", [("695", "D", "100"), ("444", "C", "100")]),     # IS
    ])
    sig = generate_income_statement(eng)["sig_detaillee"]
    expected = {
        "ventes_ht": "4000.00",
        "marge_commerciale": "400.00",          # 1000 - 600
        "production_exercice": "3000.00",
        "consommations_tiers": "500.00",        # 200 + 300
        "valeur_ajoutee": "2900.00",            # 400 + 3000 - 500
        "excedent_brut_exploitation": "1950.00",  # 2900 + 100 - 50 - 1000
        "resultat_exploitation": "1550.00",     # - 400
        "resultat_financier": "-10.00",         # 20 - 30
        "resultat_avant_impot": "1540.00",
        "resultat_exceptionnel": "-10.00",
        "participation_impots": "100.00",
        "resultat_net": "1430.00",
    }
    assert {k: sig[k] for k in expected} == expected


# ---------------------------------------------------------------------------
# 3. Bilan : totaux exacts, aucun poste négatif, comptes correcteurs déduits
# ---------------------------------------------------------------------------
_RESULT_OR_EQUITY = ("résultat", "capital", "réserve", "report")


def _is_equity(poste: str) -> bool:
    p = poste.lower()
    return any(k in p for k in _RESULT_OR_EQUITY)


@pytest.mark.parametrize("name", list(ALL))
def test_bilan_totaux_exacts(name):
    bilan = generate_balance_sheet(_engine(ALL[name]["entries"]))
    attendu = ALL[name]["total_bilan"]
    assert D(bilan["total_actif"]) == attendu
    assert D(bilan["total_passif"]) == attendu


@pytest.mark.parametrize("name", list(ALL))
def test_aucun_poste_negatif_hors_capitaux_propres(name):
    """Un compte n'apparaît que du côté indiqué par le sens de son solde :
    aucun poste d'actif ni de dette ne peut donc être négatif."""
    bilan = generate_balance_sheet(_engine(ALL[name]["entries"]))
    for r in bilan["actif"]:
        assert D(r["net"]) >= 0, r
    for r in bilan["passif"]:
        if not _is_equity(r["poste"]):
            assert D(r["montant"]) >= 0, r


def test_amortissement_deduit_de_l_actif():
    eng = _engine(CAPITAL_IMMO["entries"])
    bilan = generate_balance_sheet(eng)
    immo_net = sum(
        (D(r["net"]) for r in bilan["actif"] if "immobilisation" in r["poste"].lower()),
        D("0.00"),
    )
    assert immo_net == D("800.00")


# ---------------------------------------------------------------------------
# 4. Équilibre honnête : pas de ligne d'ajustement
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("name", list(ALL))
def test_pas_de_ligne_d_ajustement(name):
    bilan = generate_balance_sheet(_engine(ALL[name]["entries"]))
    postes = [r["poste"].lower() for r in bilan["passif"]]
    assert not any("écart" in p for p in postes), postes
    assert bilan["equilibre"] is True


def test_desequilibre_signale_et_non_masque():
    """Un compte qu'aucun poste ne reprend (classe 8) doit rendre le bilan
    déséquilibré, sans ligne d'ajustement, et l'écart doit être exposé."""
    eng = _engine([
        ("2025-01-01", [("512", "D", "1000"), ("101", "C", "1000")]),
        ("2025-06-01", [("801", "D", "100"), ("512", "C", "100")]),
    ])
    bilan = generate_balance_sheet(eng)
    assert bilan["equilibre"] is False
    assert not any("écart" in r["poste"].lower() for r in bilan["passif"])
    assert D(bilan["ecart"]) == D("-100.00")
    assert bilan["comptes_non_repris"] == ["801"]


def test_montants_au_format_francais_dans_les_documents():
    """S4.5 : la macro eur affichait « 1 200 00 » (virgule décimale effacée)."""
    from app.services.inpi_documents import (render_bilan, render_compte_resultat,
                                             render_pv_ag)

    eng = _engine(IS_RRR_IMMO["entries"])
    bilan, cr = generate_balance_sheet(eng), generate_income_statement(eng)
    for html in (render_bilan(bilan, {"name": "T"}),
                 render_compte_resultat(cr, {"name": "T"}),
                 render_pv_ag(bilan, cr, {"name": "T"})):
        text = re.sub(r"<[^>]+>", " ", html.split("<body", 1)[1])
        assert re.search(r"\d,\d{2} €", text), "aucun montant avec virgule décimale"
    text_bilan = re.sub(r"<[^>]+>", " ", render_bilan(bilan, {"name": "T"}))
    assert "1 200,00" in text_bilan and "850,00" in text_bilan
    assert "1 200 00" not in text_bilan


def test_desequilibre_visible_dans_le_document():
    from app.services.inpi_documents import render_bilan

    eng = _engine([
        ("2025-01-01", [("512", "D", "1000"), ("101", "C", "1000")]),
        ("2025-06-01", [("801", "D", "100"), ("512", "C", "100")]),
    ])
    html = render_bilan(generate_balance_sheet(eng), {"name": "TEST"})
    assert "Bilan déséquilibré" in html
    assert "801" in html
    assert "✔ Bilan équilibré" not in html


# ---------------------------------------------------------------------------
# 5. FEC : invariants indépendants du format (décision D4 en attente)
# ---------------------------------------------------------------------------
def _fec_amount(s: str) -> Decimal:
    return D((s or "0").replace(",", "."))


@pytest.mark.parametrize("name", list(ALL))
def test_fec_equilibre_et_exhaustif(name):
    eng = _engine(ALL[name]["entries"])
    fec = FECGenerator().generate(eng)
    lines = [ln for ln in fec.splitlines() if ln != ""]
    header = lines[0].split("\t")
    i_d = next(i for i, h in enumerate(header) if h.lower().endswith("debit"))
    i_c = next(i for i, h in enumerate(header) if h.lower().endswith("credit"))
    rows = [ln.split("\t") for ln in lines[1:]]
    assert len(rows) == sum(len(e.lines) for e in eng.entries)
    total_d = sum((_fec_amount(r[i_d]) for r in rows), D("0"))
    total_c = sum((_fec_amount(r[i_c]) for r in rows), D("0"))
    assert total_d == total_c == sum((e.total_debit for e in eng.entries), D("0"))
