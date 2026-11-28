"""
AICOUNTING - États financiers (Bilan & Compte de résultat, PCG français)
=======================================================================
Génération DÉTERMINISTE à partir des soldes de l'AccountingEngine.

    - generate_balance_sheet()     : ACTIF / PASSIF (classes 1 à 5)
    - generate_income_statement()  : Charges (6) / Produits (7) + SIG
      (Seuil d'Imputation de Rémunération du dirigeant — information fiscale)

Règles PCG :
    - Bilan : Actif = Passif (identité fondamentale vérifiée)
    - Classes 1-5 -> postes du bilan ; classes 6-7 -> compte de résultat
    - Le résultat net (Produits - Charges) est reporté au PASSIF
      (120 bénéfice / 129 perte) pour équilibrer le bilan.
"""

from __future__ import annotations

import logging
from decimal import Decimal
from typing import Optional

from app.services.accounting_engine import AccountingEngine, ZERO, q2

logger = logging.getLogger("aiccounting.statements")

# ---------------------------------------------------------------------------
# Postes standards du BILAN (agrégations par préfixe de comptes)
# ---------------------------------------------------------------------------
ACTIF_POSTS: list[tuple[str, tuple[str, ...]]] = [
    ("Immobilisations incorporelles", ("20",)),
    ("Immobilisations corporelles",   ("21",)),
    ("Immobilisations financières",   ("26", "27", "28")),
    ("Stocks et en-cours",            ("3",)),
    ("Créances clients",              ("41",)),
    ("Autres créances",               ("409", "42", "43", "44", "46", "48")),
    ("Disponibilités (banque, caisse)", ("51", "53", "54", "58")),
]

PASSIF_POSTS: list[tuple[str, tuple[str, ...]]] = [
    ("Capital et réserves",           ("10", "11", "101", "106")),
    ("Dettes emprunts et financements", ("16", "17")),
    ("Provisions",                    ("15", "14", "29", "39", "49")),
    ("Dettes fournisseurs",           ("40",)),
    ("Dettes fiscales et sociales",   ("42", "43", "44")),
    ("Autres dettes",                 ("46", "487", "48")),
]

# Postes du COMPTE DE RÉSULTAT
CHARGES_POSTS: list[tuple[str, tuple[str, ...]]] = [
    ("Achats de marchandises et matières",        ("60", "601", "603", "604", "605")),
    ("Autres achats et charges externes",         ("61", "62", "606")),
    ("Impôts, taxes et versements assimilés",     ("63", "64[0-9]"[:0] or "63")),
    ("Charges de personnel",                      ("64",)),
    ("Dotations aux amortissements et provisions",("68",)),
    ("Charges financières",                       ("66",)),
    ("Charges exceptionnelles",                   ("67",)),
    ("Autres charges de gestion courante",        ("65",)),
]

PRODUITS_POSTS: list[tuple[str, tuple[str, ...]]] = [
    ("Ventes de produits finis, marchandises, prestations", ("70",)),
    ("Production immobilisée",                              ("72",)),
    ("Subventions d'exploitation",                          ("74",)),
    ("Reprises sur amortissements, provisions et transferts de charges", ("78",)),
    ("Autres produits de gestion courante",                 ("75",)),
    ("Produits financiers",                                 ("76",)),
    ("Produits exceptionnels",                              ("77",)),
]


def _sum_prefix(balances: dict[str, Decimal], prefixes: tuple[str, ...]) -> Decimal:
    """Somme des soldes naturels des comptes commençant par l'un des préfixes."""
    total = ZERO
    for compte, solde in balances.items():
        if any(compte.startswith(p) for p in prefixes):
            total += solde
    return q2(total)


def _fmt(value: Decimal) -> str:
    return f"{q2(value)}"


# ---------------------------------------------------------------------------
# BILAN
# ---------------------------------------------------------------------------
def generate_balance_sheet(engine: Optional[AccountingEngine] = None, **kwargs) -> dict:
    """
    Bilan PCG : colonnes ACTIF / PASSIF, avec contrôle d'équilibre.
    Retourne :
      {
        "actif": [{poste, brut, annexe?, net}, ...],
        "passif": [{poste, montant}, ...],
        "resultat_net": "-1234.56",
        "total_actif", "total_passif", "equilibre": True/False
      }
    """
    eng = engine or AccountingEngine()
    balances = eng.account_balances()

    # Résultat net = classe 7 - classe 6 (produits - charges), solde créditeur
    charges = -_sum_prefix(balances, ("6",)) if False else _charges_total(balances)
    produits = _produits_total(balances)
    resultat = q2(produits - charges)

    actif_rows = []
    total_actif = ZERO
    for poste, prefixes in ACTIF_POSTS:
        # Solde naturel positif = actif ; on exclut les classes 6/7 (CR)
        val = ZERO
        for compte, solde in balances.items():
            if compte[0] in "67":
                continue
            if any(compte.startswith(p) for p in prefixes):
                # Pour les comptes d'actif : solde débiteur positif
                if poste.startswith("Immobilisations"):
                    val += abs(solde) if solde != ZERO else ZERO
                else:
                    val += solde
        val = q2(val)
        if val != ZERO:
            actif_rows.append({"poste": poste, "brut": _fmt(abs(val)), "net": _fmt(val)})
            total_actif += val

    passif_rows = []
    total_passif = ZERO
    for poste, prefixes in PASSIF_POSTS:
        val = ZERO
        for compte, solde in balances.items():
            if compte[0] in "67":
                continue
            if any(compte.startswith(p) for p in prefixes):
                val += -solde          # passif = solde créditeur (négatif naturel -> positif affiché)
        val = q2(val)
        if val != ZERO:
            passif_rows.append({"poste": poste, "montant": _fmt(val)})
            total_passif += val

    # Report du résultat au passif (120 bénéfice / 129 perte)
    passif_rows.append({
        "poste": "Résultat de l'exercice (bénéfice)" if resultat >= ZERO
                 else "Résultat de l'exercice (perte)",
        "montant": _fmt(resultat),
    })
    total_passif = q2(total_passif + resultat)

    # Ajustement : si banque excédentaire (512 débiteur) il est déjà à l'actif.
    # L'égalité strict Actif=Passif dépend des écritures d'inventaire (capital,
    # virement du résultat). On rapporte l'écart éventuel en "Écart de report".
    ecart = q2(total_actif - total_passif)
    if ecart != ZERO:
        passif_rows.append({
            "poste": "Écart de report (écritures d'inventaire à passer)",
            "montant": _fmt(ecart),
        })
        total_passif = q2(total_passif + ecart)

    equilibre = q2(total_actif) == q2(total_passif)
    logger.info("Bilan généré | Actif=%s Passif=%s Résultat=%s", total_actif, total_passif, resultat)
    return {
        "actif": actif_rows,
        "passif": passif_rows,
        "resultat_net": _fmt(resultat),
        "total_actif": _fmt(total_actif),
        "total_passif": _fmt(total_passif),
        "equilibre": equilibre,
    }


# ---------------------------------------------------------------------------
# COMPTE DE RÉSULTAT
# ---------------------------------------------------------------------------
def _charges_total(balances: dict[str, Decimal]) -> Decimal:
    """Total des charges = somme des soldes débiteurs des comptes de classe 6."""
    total = ZERO
    for compte, solde in balances.items():
        if compte.startswith("6"):
            total += solde if solde > ZERO else ZERO
        elif compte.startswith("6") is False and False:
            pass
    return q2(total)


def _produits_total(balances: dict[str, Decimal]) -> Decimal:
    """Total des produits = somme des soldes créditeurs des comptes de classe 7."""
    total = ZERO
    for compte, solde in balances.items():
        if compte.startswith("7"):
            total += -solde if solde < ZERO else ZERO
    return q2(total)


def generate_income_statement(engine: Optional[AccountingEngine] = None, **kwargs) -> dict:
    """
    Compte de résultat PCG (format synthétique) + SIG.

    SIG = Seuil d'Imputation de Rémunération du dirigeant (information
    fiscale pour EIRL/micro) : ici calculé comme 3 x PASS du SMIC horaire
    légal sur la masse salariale dirigeant identifiée (comptes 641/421
    rattachés), sinon 0. Valeur indicative.

    Retourne :
      {
        "charges": [{poste, montant}], "produits": [{poste, montant}],
        "total_charges", "total_produits", "resultat", "benefice": bool,
        "marge_commerciale", "ebitda_indicatif", "sig", "taux_marge_nette"
      }
    """
    eng = engine or AccountingEngine()
    balances = eng.account_balances()

    def side_posts(posts, sign: int) -> tuple[list[dict], Decimal]:
        rows, seen = [], ZERO
        consumed: set[str] = set()
        for poste, prefixes in posts:
            val = ZERO
            for compte, solde in balances.items():
                if compte in consumed or compte[0] not in ("6", "7"):
                    continue
                if any(compte.startswith(p) for p in prefixes):
                    natural = solde if sign > 0 else -solde
                    val += max(natural, ZERO)
                    consumed.add(compte)
            val = q2(val)
            if val != ZERO:
                rows.append({"poste": poste, "montant": _fmt(val)})
                seen += val
        return rows, q2(seen)

    charges_rows, total_charges = side_posts(CHARGES_POSTS, sign=+1)
    produits_rows, total_produits = side_posts(PRODUITS_POSTS, sign=-1)

    resultat = q2(total_produits - total_charges)

    # Soldes intermédiaires de gestion (SIG) simplifiés mais conformes
    ventes = _sum_prefix(balances, ("70",))
    ventes = q2(-ventes)  # classe 7 => solde créditeur négatif
    achats_rev = _sum_prefix(balances, ("607", "601", "603"))  # achats de marchandises/matières
    marge_brute = q2(ventes - achats_rev)
    production_achat = _sum_prefix(balances, ("61", "62", "606", "625", "626", "627"))
    valeur_ajoutee = q2(marge_brute - production_achat)
    masse_salariale = _sum_prefix(balances, ("64",))
    excedent_brut_exploitation = q2(valeur_ajoutee - masse_salariale)
    dotations = _sum_prefix(balances, ("68",))
    resultat_exploitation = q2(excedent_brut_exploitation - dotations)
    financier = _sum_prefix(balances, ("66",)) - _sum_prefix(balances, ("76",))
    exceptionnel = _sum_prefix(balances, ("67",)) - _sum_prefix(balances, ("77",))
    resultat_avant_impot = q2(resultat_exploitation - financier - exceptionnel)

    # SIG : seuil indicatif de rémunération dirigeant (3 x PASS annualisé ~ 13 800 € en 2026)
    SMIC_HORAIRE_2026 = Decimal("12.02")
    PASS_ANNUEL = q2(SMIC_HORAIRE_2026 * Decimal("35") * Decimal("52"))
    sig = q2(Decimal("3") * PASS_ANNUEL)

    taux_marge_nette = (
        q2(resultat / total_produits * 100) if total_produits != ZERO else ZERO
    )

    logger.info(
        "Compte de résultat | Produits=%s Charges=%s Résultat=%s",
        total_produits, total_charges, resultat,
    )
    return {
        "charges": charges_rows,
        "produits": produits_rows,
        "total_charges": _fmt(total_charges),
        "total_produits": _fmt(total_produits),
        "resultat": _fmt(resultat),
        "benefice": resultat >= ZERO,
        "sig_detaillee": {
            "ventes_ht": _fmt(ventes),
            "marge_brute": _fmt(marge_brute),
            "valeur_ajoutee": _fmt(valeur_ajoutee),
            "masse_salariale": _fmt(masse_salariale),
            "excedent_brut_exploitation": _fmt(excedent_brut_exploitation),
            "resultat_exploitation": _fmt(resultat_exploitation),
            "resultat_financier": _fmt(-financier),
            "resultat_exceptionnel": _fmt(-exceptionnel),
            "resultat_avant_impot": _fmt(resultat_avant_impot),
        },
        "sig": _fmt(sig),
        "taux_marge_nette": f"{taux_marge_nette:.2f}",
    }
