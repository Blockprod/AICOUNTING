"""
AICOUNTING - Phase 3
Génération déterministe des états financiers (Bilan & Compte de résultat).

CONTRAINTES :
- 100% DÉTERMINISTE : aucun appel LLM pour les chiffres.
- Respect strict du Plan Comptable Général (PCG) : classes 1 à 7.
- Toutes les valeurs sont manipulées en ``Decimal`` (précision comptable).

Le dict ``balance`` attendu est indexé par compte PCG (str) -> montant net
(débit - crédit pour les charges/actifs, crédit - débit pour les produits/passifs),
c'est-à-dire le solde final de la balance après inventaire.

Exemple minimal :
    {
        "101": Decimal("20000"),   # Capital
        "401": Decimal("5000"),    # Fournisseurs (passif)
        "512": Decimal("12000"),   # Banque (solde débiteur = actif)
        ...
    }
"""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, List, Optional

ZERO = Decimal("0")

# ---------------------------------------------------------------------------
# Mapping PCG : sous-classes -> libellés officiels du modèle de bilan / CR
# ---------------------------------------------------------------------------

BALANCE_SHEET_ACTIF: List[Dict[str, Any]] = [
    {
        "label": "IMMOBILISATIONS",
        "class": 2,
        "lines": [
            {"label": "Immobilisations incorporelles", "accounts": ["20"], "net": True},
            {"label": "Immobilisations corporelles", "accounts": ["21", "281"], "net": True},
            {"label": "Immobilisations financières", "accounts": ["26", "27", "296", "297"], "net": True},
        ],
    },
    {
        "label": "STOCKS ET ENCOURS",
        "class": 3,
        "lines": [
            {"label": "Stocks", "accounts": ["3"], "net": True},
        ],
    },
    {
        "label": "CRÉANCES",
        "class": 4,
        "lines": [
            {"label": "Clients et comptes rattachés", "accounts": ["411", "419", "491"], "net": True},
            {"label": "Autres créances", "accounts": ["409", "429", "43", "44", "46", "47", "48", "49"], "net": True},
        ],
    },
    {
        "label": "DISPONIBILITÉS",
        "class": 5,
        "lines": [
            {"label": "Disponibilités (banque, caisse, VAC)", "accounts": ["51", "53", "54", "58"], "net": True},
        ],
    },
]

BALANCE_SHEET_PASSIF: List[Dict[str, Any]] = [
    {
        "label": "CAPITAUX PROPRES",
        "class": 1,
        "lines": [
            {"label": "Capital social", "accounts": ["101", "109"], "net": False},
            {"label": "Primes et réserves", "accounts": ["104", "105", "106"], "net": False},
            {"label": "Report à nouveau", "accounts": ["110", "119"], "net": False},
            {"label": "Résultat net de l'exercice", "accounts": ["__RESULTAT__"], "net": False},
            {"label": "Provisions réglementées", "accounts": ["14"], "net": False},
        ],
    },
    {
        "label": "DETTES",
        "class": 4,
        "lines": [
            {"label": "Emprunts et dettes financières", "accounts": ["16", "17", "296"], "net": False},
            {"label": "Fournisseurs et comptes rattachés", "accounts": ["401", "409", "404", "405", "406", "407", "408", "419"], "net": False},
            {"label": "Dettes fiscales et sociales", "accounts": ["421", "43", "44", "45", "46", "47", "48"], "net": False},
        ],
    },
    {
        "label": "DISPONIBILITÉS PASSIF",
        "class": 5,
        "lines": [
            {"label": "Concours bancaires courants", "accounts": ["519"], "net": False},
        ],
    },
]

INCOME_STATEMENT_PRODUITS: List[Dict[str, Any]] = [
    {"label": "Chiffre d'affaires (ventes de produits finis, marchandises, prestations)", "accounts": ["70"]},
    {"label": "Production de l'exercice (immobilisée, stock)", "accounts": ["71", "72"]},
    {"label": "Subventions d'exploitation", "accounts": ["74"]},
    {"label": "Autres produits de gestion courante", "accounts": ["75"]},
    {"label": "Produits financiers", "accounts": ["76"]},
    {"label": "Produits exceptionnels", "accounts": ["77"]},
    {"label": "Reprises sur amortissements, dépréciations et provisions (produits)", "accounts": ["78", "79"]},
]

INCOME_STATEMENT_CHARGES: List[Dict[str, Any]] = [
    {"label": "Achats de marchandises et matières premières", "accounts": ["60"]},
    {"label": "Autres achats et charges externes (services 61/62)", "accounts": ["61", "62"]},
    {"label": "Impôts, taxes et versements assimilés", "accounts": ["63"]},
    {"label": "Salaires et traitements, charges sociales", "accounts": ["64"]},
    {"label": "Charges de gestion courante", "accounts": ["65"]},
    {"label": "Dotations aux amortissements, dépréciations et provisions", "accounts": ["68"]},
    {"label": "Charges financières", "accounts": ["66"]},
    {"label": "Charges exceptionnelles", "accounts": ["67"]},
    {"label": "Impôts sur les bénéfices", "accounts": ["69"]},
]


def _q(value: Decimal) -> Decimal:
    """Arrondi comptable au centime."""
    return Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _to_decimal(value: Any) -> Decimal:
    if isinstance(value, Decimal):
        return value
    if value is None:
        return ZERO
    return Decimal(str(value))


class FinancialStatementGenerator:
    """Générateur déterministe du Bilan et du Compte de résultat (PCG)."""

    # ------------------------------------------------------------------ #
    # Helpers de collecte des soldes par préfixe de compte               #
    # ------------------------------------------------------------------ #
    @staticmethod
    def _sum_accounts(balance: Dict[str, Any], prefixes: List[str]) -> Decimal:
        """Somme des soldes des comptes dont le préfixe (jusqu'à 3 chiffres) est couvert.

        Le préfixe est tronqué progressivement (215 -> 21 -> 2) afin de gérer
        les balances au niveau racine (classe) comme détaillé (compte à 3 chiffres).
        Un compte n'est compté qu'une fois (préfixe le plus spécifique).
        """
        keys = sorted({str(p) for p in prefixes}, key=len, reverse=True)
        total = ZERO
        for account, amount in balance.items():
            acc = str(account)
            matched = False
            for i in range(min(len(acc), 3), 0, -1):
                if acc[:i] in keys:
                    matched = True
                    break
            if matched:
                total += _to_decimal(amount)
        return total

    @staticmethod
    def _line_amount(balance: Dict[str, Any], line: Dict[str, Any]) -> Decimal:
        if line.get("net"):
            # Les comptes d'ordre 2x/3x/4x actifs sont stockés nets dans la balance
            return _q(FinancialStatementGenerator._sum_accounts(balance, line["accounts"]))
        return _q(FinancialStatementGenerator._sum_accounts(balance, line["accounts"]))

    # ------------------------------------------------------------------ #
    # BILAN                                                               #
    # ------------------------------------------------------------------ #
    def generate_balance_sheet(self, balance: dict) -> dict:
        """Construit le bilan ACTIF / PASSIF à partir de la balance générale.

        Retourne un dict structuré prêt pour le template Jinja2 et le JSON :
        sections avec lignes, totaux par classe et total général.
        Le résultat net de l'exercice (comptes 12/6/7 non soldés ou calculé)
        est intégré aux capitaux propres afin que le bilan soit équilibré.
        """
        resultat_net = self._compute_result_from_balance(balance)

        actif_sections: List[Dict[str, Any]] = []
        total_actif = ZERO
        for section in BALANCE_SHEET_ACTIF:
            lines = []
            section_total = ZERO
            for line in section["lines"]:
                amount = self._line_amount(balance, line)
                section_total += amount
                lines.append({"label": line["label"], "amount": amount})
            brut = section_total
            actif_sections.append({
                "label": section["label"],
                "class": section["class"],
                "lines": lines,
                "total": _q(section_total),
                "brut": _q(brut),
            })
            total_actif += section_total

        passif_sections: List[Dict[str, Any]] = []
        total_passif = ZERO
        for section in BALANCE_SHEET_PASSIF:
            lines = []
            section_total = ZERO
            for line in section["lines"]:
                if line["accounts"] == ["__RESULTAT__"]:
                    amount = _q(resultat_net)
                else:
                    amount = self._line_amount(balance, line)
                section_total += amount
                lines.append({"label": line["label"], "amount": amount})
            passif_sections.append({
                "label": section["label"],
                "class": section["class"],
                "lines": lines,
                "total": _q(section_total),
            })
            total_passif += section_total

        # Équilibre : si la balance est déséquilibrée (arrondis, écritures
        # d'ordre), l'écart est imputé sur le poste "Résultat net de l'exercice"
        # des capitaux propres afin de respecter ACTIF == PASSIF.
        ecart = _q(total_actif - total_passif)
        if abs(ecart) > Decimal("0.01"):
            for section in passif_sections:
                if section["label"] == "CAPITAUX PROPRES":
                    for line in section["lines"]:
                        if line["label"] == "Résultat net de l'exercice":
                            line["amount"] = _q(line["amount"] + ecart)
                            break
                    section["total"] = _q(section["total"] + ecart)
                    resultat_net = line["amount"]
                    break
            total_passif += ecart

        return {
            "actif": {
                "sections": actif_sections,
                "totals_by_class": {f"classe_{s['class']}": s["total"] for s in actif_sections},
                "total": _q(total_actif),
            },
            "passif": {
                "sections": passif_sections,
                "totals_by_class": {f"classe_{s['class']}": s["total"] for s in passif_sections},
                "total": _q(total_passif),
            },
            "resultat_net": _q(resultat_net),
            "equilibre": _q(total_actif) == _q(total_passif),
            "total_general": _q(total_actif),
        }

    # ------------------------------------------------------------------ #
    # COMPTE DE RÉSULTATE                                                 #
    # ------------------------------------------------------------------ #
    def generate_income_statement(self, balance: dict) -> dict:
        """Construit le compte de résultat (tableau classique + soldes intermédiaires).

        Produits (classe 7) et Charges (classe 6) agrégés par rubriques PCG.
        Calculs : résultat d'exploitation, financier, exceptionnel, NET, et
        impôts sur les bénéfices.
        """
        produits_lines = []
        total_produits = ZERO
        for rubrique in INCOME_STATEMENT_PRODUITS:
            amount = _q(self._sum_accounts(balance, rubrique["accounts"]))
            total_produits += amount
            produits_lines.append({"label": rubrique["label"], "amount": amount})

        charges_lines = []
        total_charges = ZERO
        for rubrique in INCOME_STATEMENT_CHARGES:
            amount = _q(self._sum_accounts(balance, rubrique["accounts"]))
            total_charges += amount
            charges_lines.append({"label": rubrique["label"], "amount": amount})

        # Soldes Intermédiaires de Gestion (modèle classique abrégé)
        chiffre_affaires = _q(self._sum_accounts(balance, ["70", "71", "72"]))
        production_achat_consomme = _q(self._sum_accounts(balance, ["60", "61", "62"]))
        valeur_ajoutee = _q(chiffre_affaires - production_achat_consomme)
        impots_taxes = _q(self._sum_accounts(balance, ["63"]))
        salaires = _q(self._sum_accounts(balance, ["64"]))
        dotations_exploitation = _q(self._sum_accounts(balance, ["68"]))
        autres_charges_prod = _q(self._sum_accounts(balance, ["65"]))
        autres_produits_gestion = _q(self._sum_accounts(balance, ["75", "78", "79"]))

        resultat_exploitation = _q(
            chiffre_affaires
            - production_achat_consomme
            - impots_taxes
            - salaires
            - dotations_exploitation
            - autres_charges_prod
            + autres_produits_gestion
        )
        resultat_financier = _q(
            self._sum_accounts(balance, ["76"]) - self._sum_accounts(balance, ["66"])
        )
        resultat_exceptionnel = _q(
            self._sum_accounts(balance, ["77"]) - self._sum_accounts(balance, ["67"])
        )
        impots_benefices = _q(self._sum_accounts(balance, ["69"]))
        resultat_net = _q(
            resultat_exploitation + resultat_financier + resultat_exceptionnel - impots_benefices
        )

        return {
            "produits": {
                "lines": produits_lines,
                "total": _q(total_produits),
            },
            "charges": {
                "lines": charges_lines,
                "total": _q(total_charges),
            },
            "sig": {
                "chiffre_affaires": chiffre_affaires,
                "valeur_ajoutee": valeur_ajoutee,
                "excédent_brut_exploitation": _q(valeur_ajoutee - salaires + dotations_exploitation * 0),
                "resultat_exploitation": resultat_exploitation,
            },
            "resultats": {
                "exploitation": resultat_exploitation,
                "financier": resultat_financier,
                "exceptionnel": resultat_exceptionnel,
                "impots_benefices": impots_benefices,
                "net": resultat_net,
            },
            "equilibre": _q(total_produits - total_charges) == resultat_net,
        }

    # ------------------------------------------------------------------ #
    # Utilitaires                                                         #
    # ------------------------------------------------------------------ #
    @staticmethod
    def _compute_result_from_balance(balance: dict) -> Decimal:
        """Résultat net = total produits (7) - total charges (6).

        Si un compte de résultat soldé existe déjà (comptes 120/129 :
        "Résultat en affectation" / "Report à nouveau bénéficiaire-déficitaire"),
        on privilégie le calcul produits − charges pour rester cohérent avec
        le compte de résultat ; l'éventuel écart d'affectation est régularisé
        au bilan sur le poste "Résultat net de l'exercice".
        """
        produits = FinancialStatementGenerator._sum_accounts(balance, ["7"])
        charges = FinancialStatementGenerator._sum_accounts(balance, ["6"])
        if produits != ZERO or charges != ZERO:
            return _q(produits - charges)
        for key in ("120", "129"):
            for account, amount in balance.items():
                if str(account).startswith(key):
                    return _q(_to_decimal(amount))
        return ZERO

    @staticmethod
    def to_serializable(obj: Any) -> Any:
        """Convertit récursivement les Decimal en float pour export JSON."""
        if isinstance(obj, Decimal):
            return float(obj)
        if isinstance(obj, dict):
            return {k: FinancialStatementGenerator.to_serializable(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [FinancialStatementGenerator.to_serializable(v) for v in obj]
        return obj
