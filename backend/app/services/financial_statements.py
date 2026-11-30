"""
AICOUNTING - États financiers (Bilan & Compte de résultat, PCG français)
=======================================================================
Génération DÉTERMINISTE à partir des soldes de l'AccountingEngine.

    - generate_balance_sheet()     : ACTIF / PASSIF (classes 1 à 5)
    - generate_income_statement()  : Charges (6) / Produits (7) + soldes
      intermédiaires de gestion (SIG, indicateurs de gestion simplifiés)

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
# Postes du BILAN (ordre d'affichage)
# ---------------------------------------------------------------------------
# Chaque compte des classes 1 à 5 est repris UNE seule fois, du côté indiqué
# par la nature du compte et, pour les comptes de tiers et de trésorerie, par
# le SENS de son solde (principe de non-compensation). Les amortissements et
# dépréciations (28, 29, 39, 49, 59) viennent en diminution de l'actif
# correspondant. Libellés provisoires : modèle définitif = décision D6.
IMMO_INCORPORELLES = "Immobilisations incorporelles"
IMMO_CORPORELLES = "Immobilisations corporelles"
IMMO_FINANCIERES = "Immobilisations financières"
STOCKS = "Stocks et en-cours"
CREANCES_CLIENTS = "Créances clients"
AUTRES_CREANCES = "Autres créances"
VMP = "Valeurs mobilières de placement"
DISPONIBILITES = "Disponibilités (banque, caisse)"
CHARGES_CONSTATEES_AVANCE = "Charges constatées d'avance"

CAPITAL_RESERVES = "Capital et réserves"
PROVISIONS = "Provisions"
EMPRUNTS = "Dettes emprunts et financements"
CONCOURS_BANCAIRES = "Concours bancaires courants"
DETTES_FOURNISSEURS = "Dettes fournisseurs"
DETTES_FISCALES_SOCIALES = "Dettes fiscales et sociales"
AUTRES_DETTES = "Autres dettes"
PRODUITS_CONSTATES_AVANCE = "Produits constatés d'avance"

ACTIF_ORDER: list[str] = [
    IMMO_INCORPORELLES, IMMO_CORPORELLES, IMMO_FINANCIERES, STOCKS,
    CREANCES_CLIENTS, AUTRES_CREANCES, VMP, DISPONIBILITES, CHARGES_CONSTATEES_AVANCE,
]
PASSIF_ORDER: list[str] = [
    CAPITAL_RESERVES, PROVISIONS, EMPRUNTS, CONCOURS_BANCAIRES, DETTES_FOURNISSEURS,
    DETTES_FISCALES_SOCIALES, AUTRES_DETTES, PRODUITS_CONSTATES_AVANCE,
]

# Comptes correcteurs d'actif -> poste diminué (préfixe le plus long d'abord).
_CONTRA_ASSETS: list[tuple[str, str]] = [
    ("280", IMMO_INCORPORELLES), ("290", IMMO_INCORPORELLES),
    ("296", IMMO_FINANCIERES), ("297", IMMO_FINANCIERES),
    ("491", CREANCES_CLIENTS),
    ("28", IMMO_CORPORELLES), ("29", IMMO_CORPORELLES),
    ("39", STOCKS), ("49", AUTRES_CREANCES), ("59", VMP),
]

ACTIF, AMORT, PASSIF = "actif", "amort", "passif"


def _bilan_poste(compte: str, solde: Decimal) -> Optional[tuple[str, str]]:
    """Classe un compte de bilan : (côté, poste), côté ∈ {actif, amort, passif}.

    Retourne None pour un compte qu'aucun poste ne reprend (classes 6 à 9 ou
    numéro non reconnu) : il n'est PAS réparti arbitrairement.
    """
    c1, c2 = compte[:1], compte[:2]
    debiteur = solde >= ZERO
    for prefix, poste in _CONTRA_ASSETS:
        if compte.startswith(prefix):
            return AMORT, poste
    if c1 == "1":
        if c2 in ("10", "11", "12", "13"):
            return PASSIF, CAPITAL_RESERVES
        if c2 in ("14", "15"):
            return PASSIF, PROVISIONS
        if c2 in ("16", "17", "18"):
            return PASSIF, EMPRUNTS
        return None
    if c1 == "2":
        if c2 == "20":
            return ACTIF, IMMO_INCORPORELLES
        if c2 in ("21", "22", "23"):
            return ACTIF, IMMO_CORPORELLES
        if c2 in ("26", "27"):
            return ACTIF, IMMO_FINANCIERES
        return None
    if c1 == "3":
        return ACTIF, STOCKS
    if c1 == "4":
        if compte.startswith("486"):
            return (ACTIF, CHARGES_CONSTATEES_AVANCE) if debiteur else (PASSIF, AUTRES_DETTES)
        if compte.startswith("487"):
            return (ACTIF, AUTRES_CREANCES) if debiteur else (PASSIF, PRODUITS_CONSTATES_AVANCE)
        if c2 == "40":
            return (ACTIF, AUTRES_CREANCES) if debiteur else (PASSIF, DETTES_FOURNISSEURS)
        if c2 == "41":
            return (ACTIF, CREANCES_CLIENTS) if debiteur else (PASSIF, AUTRES_DETTES)
        if c2 in ("42", "43", "44"):
            return (ACTIF, AUTRES_CREANCES) if debiteur else (PASSIF, DETTES_FISCALES_SOCIALES)
        if c2 in ("45", "46", "47", "48"):
            return (ACTIF, AUTRES_CREANCES) if debiteur else (PASSIF, AUTRES_DETTES)
        return None
    if c1 == "5":
        if c2 == "50":
            return ACTIF, VMP
        if c2 in ("51", "52", "53", "54", "58"):
            return (ACTIF, DISPONIBILITES) if debiteur else (PASSIF, CONCOURS_BANCAIRES)
        return None
    return None

# Postes du COMPTE DE RÉSULTAT
CHARGES_POSTS: list[tuple[str, tuple[str, ...]]] = [
    ("Achats de marchandises et matières",        ("60", "601", "603", "604", "605")),
    ("Autres achats et charges externes",         ("61", "62", "606")),
    ("Impôts, taxes et versements assimilés",     ("63",)),
    ("Charges de personnel",                      ("64",)),
    ("Dotations aux amortissements et provisions",("68",)),
    ("Charges financières",                       ("66",)),
    ("Charges exceptionnelles",                   ("67",)),
    ("Autres charges de gestion courante",        ("65",)),
    # Postes ajoutés à titre provisoire (S1.1) pour que le total des charges
    # reprenne TOUS les comptes de classe 6 ; modèle définitif : décision D6.
    ("Participation des salariés et impôts sur les bénéfices", ("69",)),
]

# Libellé de la ligne qui reprend les comptes de classe 6/7 qu'aucun poste ne
# couvre : garantit que Σ postes = -Σ soldes des classes 6/7.
CHARGES_NON_VENTILEES = "Autres charges (comptes non ventilés)"
PRODUITS_NON_VENTILES = "Autres produits (comptes non ventilés)"

PRODUITS_POSTS: list[tuple[str, tuple[str, ...]]] = [
    ("Ventes de produits finis, marchandises, prestations", ("70",)),
    ("Production immobilisée",                              ("72",)),
    ("Subventions d'exploitation",                          ("74",)),
    ("Reprises sur amortissements, provisions et transferts de charges", ("78",)),
    ("Autres produits de gestion courante",                 ("75",)),
    ("Produits financiers",                                 ("76",)),
    ("Produits exceptionnels",                              ("77",)),
    # Postes ajoutés à titre provisoire (S1.1) ; modèle définitif : décision D6.
    ("Production stockée",                                  ("71",)),
    ("Transferts de charges",                               ("79",)),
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


def compute_result(balances: dict[str, Decimal]) -> Decimal:
    """Résultat de l'exercice = -Σ soldes naturels des comptes de classes 6 et 7.

    Source UNIQUE du résultat pour le bilan ET le compte de résultat : les
    comptes de sens inverse (609 RRR obtenus, 709 RRR accordés…) et les
    comptes 69/71/79 y sont inclus, sans troncature.
    """
    return q2(-sum(
        (solde for compte, solde in balances.items() if compte[:1] in ("6", "7")),
        ZERO,
    ))


def _nat(balances: dict[str, Decimal], prefixes: tuple[str, ...],
         exclude: tuple[str, ...] = (), produit: bool = False) -> Decimal:
    """Somme des soldes NATURELS (charge = débiteur positif, produit =
    créditeur positif) des comptes commençant par `prefixes`, hors `exclude`."""
    total = ZERO
    for compte, solde in balances.items():
        if any(compte.startswith(p) for p in prefixes) and \
                not any(compte.startswith(e) for e in exclude):
            total += -solde if produit else solde
    return q2(total)


def compute_sig(balances: dict[str, Decimal]) -> dict[str, Decimal]:
    """Soldes intermédiaires de gestion (cascade standard du PCG).

    Chaque compte des classes 6 et 7 est repris une seule fois : la cascade
    aboutit exactement au résultat net (contrôlé dans le compte de résultat).
    Les clés historiques (ventes_ht, marge_brute, resultat_avant_impot…) sont
    conservées pour les consommateurs existants ; marge_brute = marge
    commerciale.
    """
    P = lambda pre, exc=(): _nat(balances, pre, exc, produit=True)  # noqa: E731
    C = lambda pre, exc=(): _nat(balances, pre, exc)                 # noqa: E731

    chiffre_affaires = P(("70",))
    ventes_marchandises = P(("707", "7097"))
    cout_achat_marchandises = C(("607", "6087", "6097", "6037"))
    marge_commerciale = q2(ventes_marchandises - cout_achat_marchandises)
    production = q2(P(("70",), ("707", "7097")) + P(("71", "72")))
    consommations = C(("60", "61", "62"), ("607", "6087", "6097", "6037"))
    valeur_ajoutee = q2(marge_commerciale + production - consommations)
    subventions = P(("74",))
    impots_taxes = C(("63",))
    charges_personnel = C(("64",))
    ebe = q2(valeur_ajoutee + subventions - impots_taxes - charges_personnel)
    resultat_exploitation = q2(
        ebe
        + P(("75", "78", "79"), ("786", "787", "796", "797"))
        - C(("65", "68"), ("686", "687"))
    )
    resultat_financier = q2(P(("76", "786", "796")) - C(("66", "686")))
    rcai = q2(resultat_exploitation + resultat_financier)
    resultat_exceptionnel = q2(P(("77", "787", "797")) - C(("67", "687")))
    participation_impots = C(("69",))
    resultat_net = q2(rcai + resultat_exceptionnel - participation_impots)
    return {
        "ventes_ht": chiffre_affaires,
        "marge_commerciale": marge_commerciale,
        "marge_brute": marge_commerciale,
        "production_exercice": production,
        "consommations_tiers": consommations,
        "valeur_ajoutee": valeur_ajoutee,
        "masse_salariale": charges_personnel,
        "excedent_brut_exploitation": ebe,
        "resultat_exploitation": resultat_exploitation,
        "resultat_financier": resultat_financier,
        "resultat_avant_impot": rcai,
        "resultat_exceptionnel": resultat_exceptionnel,
        "participation_impots": participation_impots,
        "resultat_net": resultat_net,
    }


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

    # Résultat net : source unique partagée avec le compte de résultat
    resultat = compute_result(balances)

    brut: dict[str, Decimal] = {p: ZERO for p in ACTIF_ORDER}
    amort: dict[str, Decimal] = {p: ZERO for p in ACTIF_ORDER}
    passif: dict[str, Decimal] = {p: ZERO for p in PASSIF_ORDER}
    comptes_non_repris: list[str] = []
    for compte, solde in sorted(balances.items()):
        if solde == ZERO or compte[:1] in ("6", "7"):
            continue
        classement = _bilan_poste(compte, solde)
        if classement is None:
            comptes_non_repris.append(compte)
            continue
        cote, poste = classement
        if cote == ACTIF:
            brut[poste] += solde
        elif cote == AMORT:
            amort[poste] += -solde      # solde créditeur -> montant positif déduit
        else:
            passif[poste] += -solde     # passif = solde créditeur affiché en positif
    if comptes_non_repris:
        logger.warning("Comptes non repris au bilan : %s", ", ".join(comptes_non_repris))

    actif_rows = []
    total_actif = ZERO
    for poste in ACTIF_ORDER:
        b, a = q2(brut[poste]), q2(amort[poste])
        if b == ZERO and a == ZERO:
            continue
        net = q2(b - a)
        row = {"poste": poste, "brut": _fmt(b), "net": _fmt(net)}
        if a != ZERO:
            row["amortissement"] = _fmt(a)
        actif_rows.append(row)
        total_actif += net

    passif_rows = []
    total_passif = ZERO
    for poste in PASSIF_ORDER:
        val = q2(passif[poste])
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

    # Aucun ajustement : un écart signale une erreur (compte non repris, etc.)
    # et doit rester visible. Le blocage éventuel des documents relève de D10.
    ecart = q2(total_actif - total_passif)
    equilibre = ecart == ZERO
    if not equilibre:
        logger.warning("Bilan déséquilibré : Actif=%s Passif=%s Écart=%s",
                       total_actif, total_passif, ecart)
    logger.info("Bilan généré | Actif=%s Passif=%s Résultat=%s", total_actif, total_passif, resultat)
    return {
        "actif": actif_rows,
        "passif": passif_rows,
        "resultat_net": _fmt(resultat),
        "total_actif": _fmt(total_actif),
        "total_passif": _fmt(total_passif),
        "equilibre": equilibre,
        "ecart": _fmt(ecart),
        "comptes_non_repris": comptes_non_repris,
    }


# ---------------------------------------------------------------------------
# COMPTE DE RÉSULTAT
# ---------------------------------------------------------------------------
def generate_income_statement(engine: Optional[AccountingEngine] = None, **kwargs) -> dict:
    """
    Compte de résultat PCG (format synthétique) + soldes intermédiaires de
    gestion (SIG) simplifiés (formules à compléter : étape S4.4).

    Retourne :
      {
        "charges": [{poste, montant}], "produits": [{poste, montant}],
        "total_charges", "total_produits", "resultat", "benefice": bool,
        "sig_detaillee": {...}, "taux_marge_nette"
      }
    """
    eng = engine or AccountingEngine()
    balances = eng.account_balances()

    def side_posts(posts, classe: str, sign: int,
                   reste_libelle: str) -> tuple[list[dict], Decimal]:
        """Montants NETS par poste (un compte de sens inverse, ex. 609, vient
        en diminution de son poste). Chaque compte de la classe est repris une
        seule fois ; ceux qu'aucun poste ne couvre vont dans `reste_libelle`."""
        rows, seen = [], ZERO
        consumed: set[str] = set()
        for poste, prefixes in posts:
            val = ZERO
            for compte, solde in balances.items():
                if compte in consumed or compte[:1] != classe:
                    continue
                if any(compte.startswith(p) for p in prefixes):
                    val += solde if sign > 0 else -solde
                    consumed.add(compte)
            val = q2(val)
            if val != ZERO:
                rows.append({"poste": poste, "montant": _fmt(val)})
                seen += val
        reste = q2(sum(
            ((solde if sign > 0 else -solde)
             for compte, solde in balances.items()
             if compte[:1] == classe and compte not in consumed),
            ZERO,
        ))
        if reste != ZERO:
            rows.append({"poste": reste_libelle, "montant": _fmt(reste)})
            seen += reste
        return rows, q2(seen)

    charges_rows, total_charges = side_posts(CHARGES_POSTS, "6", +1, CHARGES_NON_VENTILEES)
    produits_rows, total_produits = side_posts(PRODUITS_POSTS, "7", -1, PRODUITS_NON_VENTILES)

    resultat = compute_result(balances)
    # Garde-fou : Σ postes de produits - Σ postes de charges = résultat unique.
    if q2(total_produits - total_charges) != resultat:  # ne doit jamais arriver
        logger.error("CR incohérent : produits-charges=%s != résultat=%s",
                     total_produits - total_charges, resultat)

    sig = compute_sig(balances)
    if sig["resultat_net"] != resultat:  # ne doit jamais arriver (cascade exhaustive)
        logger.error("SIG incohérents : résultat SIG=%s != résultat=%s",
                     sig["resultat_net"], resultat)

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
        "sig_detaillee": {k: _fmt(v) for k, v in sig.items()},
        "taux_marge_nette": f"{taux_marge_nette:.2f}",
    }
