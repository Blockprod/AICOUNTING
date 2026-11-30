"""
AICOUNTING - Moteur comptable DÉTERMINISTE (partie double, PCG français)
========================================================================
⚠️  AUCUN LLM ici : toutes les écritures sont générées par des règles
    déterministes (Decimal, arrondis banker's rounding HALF_UP au centime).

Garanties :
    - ΣDébits == ΣCrédits pour chaque écriture (sinon UnbalancedEntryError)
    - TVA automatique paramétrable :
        20%  -> 44566 (TVA déductible sur autres biens et services / sur Achats)
        10%  -> 44571 (TVA collectée sur ventes / taux normal réduit — 1re tranche)
        5.5% -> 44572 (TVA collectée — 2e taux réduit)
        2.1% -> 44573 (TVA collectée — taux particulier)
      En achat : la TVA est DÉDUCTIBLE (débit d'un compte 4456x).
      En vente : la TVA est COLLECTÉE (crédit du compte 4457x).
    - generate_balance() -> Balance Générale (mouvements + soldes, équilibrée)

Usage :
    engine = AccountingEngine()
    entry = engine.create_double_entry(
        debit={"compte": "607", "libelle": "Achat marchandises"},
        credit={"compte": "512", "libelle": "Banque"},
        amount=Decimal("120.00"),
    )
    balance = engine.generate_balance()
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date as date_type
from decimal import Decimal, ROUND_HALF_UP
from typing import Iterable, Optional

logger = logging.getLogger("aiccounting.engine")

CENTIME = Decimal("0.01")
ZERO = Decimal("0.00")


def q2(value) -> Decimal:
    """Arrondi comptable deterministic au centime (ROUND_HALF_UP)."""
    return Decimal(str(value)).quantize(CENTIME, rounding=ROUND_HALF_UP)


# ---------------------------------------------------------------------------
# Tables de TVA (PCG)
# ---------------------------------------------------------------------------
# TVA DÉDUCTIBLE sur achats (débitée)
# Règle AICOUNTING : 44566 pour toute TVA déductible courante
# (44567 réservé au crédit de TVA à reporter). À faire valider par l'expert-comptable.
TVA_DEDUCTIBLE_ACCOUNTS: dict[str, str] = {
    "20.0": "44566",
    "10.0": "44566",
    "5.5": "44566",
    "2.1": "44566",
}
TVA_DEDUCTIBLE_DEFAULT = "44566"

# TVA COLLECTÉE sur ventes (créditée)
TVA_COLLECTEE_ACCOUNTS: dict[str, str] = {
    "20.0": "44571",   # TVA collectée taux normal
    "10.0": "44571",   # (certains plans séparent 44571/44572 : voir ci-dessous)
    "5.5": "44572",    # TVA collectée taux réduit
    "2.1": "44573",    # TVA collectée taux particulier
}

# Mapping demandé par le cahier des charges AICOUNTING (règle stricte) :
#     20% -> 44566 (déductible), 10% -> 44571, 5.5% -> 44572, 2.1% -> 44573
TVA_RATE_TO_ACCOUNT: dict[str, str] = {
    "20.0": "44566",
    "10.0": "44571",
    "5.5": "44572",
    "2.1": "44573",
}

VALID_TVA_RATES = {"0.0", "2.1", "5.5", "10.0", "20.0"}


class UnbalancedEntryError(ValueError):
    """Écriture non équilibrée : ΣDébits != ΣCrédits."""


class InvalidAccountError(ValueError):
    """Numéro de compte PCG invalide."""


# ---------------------------------------------------------------------------
# Modèles de données
# ---------------------------------------------------------------------------
@dataclass
class Line:
    """Une ligne d'écriture (sens débit ou crédit)."""
    compte: str
    libelle: str
    montant: Decimal          # toujours positif
    sens: str                 # "D" ou "C"

    def __post_init__(self) -> None:
        self.montant = q2(self.montant)
        if self.montant < ZERO:
            raise ValueError(f"Le montant d'une ligne doit être positif : {self.montant}")
        if self.sens not in ("D", "C"):
            raise ValueError(f"Sens invalide '{self.sens}' (attendu 'D' ou 'C')")
        validate_account(self.compte)


@dataclass
class JournalEntry:
    """Écriture comptable en partie double."""
    numero: int
    date: str
    piece: str
    libelle: str
    lines: list[Line] = field(default_factory=list)

    @property
    def total_debit(self) -> Decimal:
        return q2(sum((l.montant for l in self.lines if l.sens == "D"), ZERO))

    @property
    def total_credit(self) -> Decimal:
        return q2(sum((l.montant for l in self.lines if l.sens == "C"), ZERO))

    def is_balanced(self) -> bool:
        return self.total_debit == self.total_credit


def validate_account(compte: str) -> str:
    """Valide un numéro de compte PCG : 1 chiffre (classe) à 8 chiffres."""
    c = str(compte).strip()
    if not c.isdigit() or not (1 <= len(c) <= 8) or c[0] not in "123456789":
        raise InvalidAccountError(f"Compte PCG invalide : {compte!r}")
    return c


# Libellés officiels (extrait utile pour l'export FEC / balance)
ACCOUNT_LABELS: dict[str, str] = {
    "401": "Fournisseurs",
    "421": "Personnel - Rémunérations dues",
    "431": "Sécurité sociale (URSSAF)",
    "444": "État - Impôt sur les bénéfices",
    "44566": "TVA déductible sur autres biens et services",
    "44567": "TVA déductible sur immobilisations",
    "44568": "TVA déductible sur autres biens et services (taux particuliers)",
    "44571": "TVA collectée",
    "44572": "TVA collectée - taux réduits",
    "44573": "TVA collectée - taux particuliers",
    "44551": "TVA à décaisser",
    "471": "Compte transitoire d'import CSV",
    "512": "Banque",
    "581": "Virements internes",
    "6061": "Fournitures non stockables - Énergie",
    "6063": "Fournitures d'entretien et de petit équipement",
    "607": "Achats de marchandises",
    "616": "Primes d'assurance",
    "619": "Déplacements, missions et réceptions",
    "622": "Rémunérations d'intermédiaires et honoraires",
    "625": "Frais de télécommunications",
    "626": "Frais postaux et de télécommunications",
    "627": "Services bancaires et assimilés",
    "641": "Rémunérations du personnel",
    "651": "Redevances pour concessions, brevets, licences",
    "661": "Charges d'intérêts",
    "671": "Charges exceptionnelles sur opérations de gestion",
    "706": "Prestations de services",
    "707": "Ventes de marchandises",
    "758": "Produits divers de gestion courante",
}


def account_label(compte: str) -> str:
    """Retourne le libellé officiel connu d'un compte, sinon ''."""
    if compte in ACCOUNT_LABELS:
        return ACCOUNT_LABELS[compte]
    # Repli sur le compte parent (ex. 6071 -> 607)
    for cut in range(len(compte) - 1, 1, -1):
        parent = compte[:cut]
        if parent in ACCOUNT_LABELS:
            return ACCOUNT_LABELS[parent]
    return ""


# ---------------------------------------------------------------------------
# Moteur
# ---------------------------------------------------------------------------
class AccountingEngine:
    """
    Moteur de partie double déterministe.

    Stocke les écritures validées et produit :
        - la Balance Générale (generate_balance)
        - le Grand Livre par compte (general_ledger)
    """

    BANK_ACCOUNT = "512"

    def __init__(self) -> None:
        self.entries: list[JournalEntry] = []
        self._counter = 0
        # Compteurs d'import (observabilité / diagnostic des rejets silencieux)
        self.import_stats = {"nb_lues": 0, "nb_ecritures": 0, "nb_ambigues": 0,
                             "nb_soulees": 0, "nb_comptes_invalides": 0}
        # Statistiques et rejets du DERNIER appel à import_transactions().
        self.last_import: dict = {}
        logger.info("AccountingEngine initialisé (moteur déterministe, sans LLM)")

    # ------------------------------------------------------------------
    # Écriture simple 1 débit / 1 crédit
    # ------------------------------------------------------------------
    def create_double_entry(
        self,
        debit: dict | str,
        credit: dict | str,
        amount: Decimal,
        *,
        date: str = "",
        piece: str = "",
        libelle: str = "",
    ) -> JournalEntry:
        """
        Crée une écriture à deux lignes (1 débit, 1 crédit) et vérifie
        immédiatement ΣDébits == ΣCrédits.

        debit / credit : compte ("607") ou dict {"compte": ..., "libelle": ...}
        amount         : Decimal (> 0)
        Lève UnbalancedEntryError si l'écriture n'est pas équilibrée.
        """
        d_compte, d_lib = self._decode_side(debit, libelle)
        c_compte, c_lib = self._decode_side(credit, libelle)
        amount = q2(amount)
        if amount <= ZERO:
            raise ValueError(f"Le montant de l'écriture doit être > 0 : {amount}")

        entry = self.add_lines(
            [
                Line(compte=d_compte, libelle=d_lib, montant=amount, sens="D"),
                Line(compte=c_compte, libelle=c_lib, montant=amount, sens="C"),
            ],
            date=date,
            piece=piece,
            libelle=libelle or f"{d_compte} / {c_compte}",
        )
        return entry

    @staticmethod
    def _decode_side(side: dict | str, default_libelle: str) -> tuple[str, str]:
        if isinstance(side, str):
            return validate_account(side), default_libelle
        compte = validate_account(str(side.get("compte", "")))
        libelle = str(side.get("libelle", "") or default_libelle)
        return compte, libelle

    # ------------------------------------------------------------------
    # Écriture multi-lignes (base de tout)
    # ------------------------------------------------------------------
    def add_lines(
        self,
        lines: Iterable[Line],
        *,
        date: str = "",
        piece: str = "",
        libelle: str = "",
    ) -> JournalEntry:
        """Ajoute une écriture complète après contrôle strict d'équilibre."""
        lines = list(lines)
        if not lines:
            raise ValueError("Une écriture doit contenir au moins une ligne.")
        self._counter += 1
        entry = JournalEntry(
            numero=self._counter,
            date=date or date_type.today().isoformat(),
            piece=piece or f"PCG-{self._counter:06d}",
            libelle=libelle or "Écriture",
            lines=lines,
        )
        if not entry.is_balanced():
            self._counter -= 1
            raise UnbalancedEntryError(
                f"Écriture #{entry.numero} déséquilibrée : "
                f"ΣDébits={entry.total_debit} != ΣCrédits={entry.total_credit}"
            )
        self.entries.append(entry)
        logger.debug("Écriture #%d ajoutée (%s) D=%s C=%s", entry.numero, entry.libelle,
                     entry.total_debit, entry.total_credit)
        return entry

    # ------------------------------------------------------------------
    # Facture d'ACHAT HT + TVA (déterministe)
    #   Ex. Amazon 120 € HT @20% :
    #       607 débit 120.00 | 44566 débit 24.00 | 512 crédit 144.00
    # ------------------------------------------------------------------
    def record_purchase(
        self,
        compte_charge: str,
        amount_ht,
        tva_rate: str = "20.0",
        *,
        bank_account: str = BANK_ACCOUNT,
        date: str = "",
        piece: str = "",
        libelle: str = "",
    ) -> JournalEntry:
        ht = q2(amount_ht)
        rate = self._normalize_rate(tva_rate)
        tva = q2(ht * Decimal(rate) / Decimal("100"))
        ttc = q2(ht + tva)
        tva_compte = TVA_DEDUCTIBLE_ACCOUNTS.get(rate, TVA_DEDUCTIBLE_DEFAULT) if rate != "0.0" else None

        lines = [Line(compte=validate_account(compte_charge), libelle=libelle, montant=ht, sens="D")]
        if tva > ZERO and tva_compte:
            lines.append(Line(compte=tva_compte, libelle=f"TVA déductible {rate}%", montant=tva, sens="D"))
        lines.append(Line(compte=bank_account, libelle=libelle, montant=ttc, sens="C"))
        return self.add_lines(lines, date=date, piece=piece, libelle=libelle or f"Achat {compte_charge}")

    # ------------------------------------------------------------------
    # Facture de VENTE HT + TVA (déterministe)
    #   Ex. Client 500 € HT @20% :
    #       512 débit 600.00 | 706 crédit 500.00 | 44571 crédit 100.00
    # ------------------------------------------------------------------
    def record_sale(
        self,
        compte_produit: str,
        amount_ht,
        tva_rate: str = "20.0",
        *,
        bank_account: str = BANK_ACCOUNT,
        date: str = "",
        piece: str = "",
        libelle: str = "",
    ) -> JournalEntry:
        ht = q2(amount_ht)
        rate = self._normalize_rate(tva_rate)
        tva = q2(ht * Decimal(rate) / Decimal("100"))
        ttc = q2(ht + tva)
        tva_compte = TVA_COLLECTEE_ACCOUNTS.get(rate, "44571") if rate != "0.0" else None

        lines = [Line(compte=bank_account, libelle=libelle, montant=ttc, sens="D")]
        lines.append(Line(compte=validate_account(compte_produit), libelle=libelle, montant=ht, sens="C"))
        if tva > ZERO and tva_compte:
            lines.append(Line(compte=tva_compte, libelle=f"TVA collectée {rate}%", montant=tva, sens="C"))
        return self.add_lines(lines, date=date, piece=piece, libelle=libelle or f"Vente {compte_produit}")

    # ------------------------------------------------------------------
    # Transaction bancaire classifiée -> écriture automatiques
    # ------------------------------------------------------------------
    def import_transactions(
        self,
        transactions: Iterable[dict],
        *,
        tva_included: bool = True,
        tva_rate: str = "20.0",
    ) -> list[JournalEntry]:
        """
        Convertit des transactions bancaires classifiées (issues du
        classifier : compte_pcg, debit, credit, libelle...) en écritures.

        Cas simple (par défaut tva_included=True sur un relevé bancaire) :
            Dépense 100 € via compte 607 :
                607 débit 83.33 | 44566 débit 16.67 | 512 crédit 100.00
            Recette 100 € via compte 707 :
                512 débit 100.00 | 707 crédit 83.33 | 44571 crédit 16.67
        Les comptes de tiers/banque (classes 1,2,4,5) ne sont pas TVA-és.

        Rejetées (motif dans self.last_import["rejets"]) : compte manquant ou
        invalide, classes 8/9, contrepartie égale au compte de banque,
        opération soldée (D = C), montant nul.
        """
        entries: list[JournalEntry] = []
        # Statistiques de CET appel (en plus du cumul self.import_stats) et
        # motifs de rejet par transaction, renvoyés au client par l'API.
        self.last_import = {"nb_lues": 0, "nb_ecritures": 0, "nb_ambigues": 0,
                            "nb_soulees": 0, "nb_comptes_invalides": 0,
                            "nb_ignorees": 0, "rejets": []}

        def _count(key: str) -> None:
            self.import_stats[key] = self.import_stats.get(key, 0) + 1
            self.last_import[key] += 1

        def _reject(tx: dict, key: str, raison: str) -> None:
            _count(key)
            self.last_import["rejets"].append({"id": tx.get("id"), "raison": raison})

        for tx in transactions:
            _count("nb_lues")
            raw_compte = str(tx.get("compte_pcg") or "").strip()
            if not raw_compte:
                # Plus de compte 607 implicite : une ligne non classée n'est pas
                # comptabilisée « au hasard » en achat de marchandises.
                _reject(tx, "nb_comptes_invalides", "compte PCG manquant")
                continue
            try:
                compte = validate_account(raw_compte)
            except InvalidAccountError:
                logger.warning("Compte PCG invalide (%r) — transaction #%s ignorée",
                               tx.get("compte_pcg"), tx.get("id"))
                _reject(tx, "nb_comptes_invalides",
                        f"compte PCG invalide : {tx.get('compte_pcg')!r}")
                continue
            if compte[0] in ("8", "9"):
                _reject(tx, "nb_comptes_invalides",
                        f"compte {compte} : classes 8 et 9 hors comptabilité générale")
                continue
            if compte == self.BANK_ACCOUNT:
                _reject(tx, "nb_comptes_invalides",
                        f"compte {compte} : contrepartie identique au compte de banque")
                continue
            debit = q2(tx.get("debit", 0) or 0)
            credit = q2(tx.get("credit", 0) or 0)
            libelle = str(tx.get("libelle", ""))[:250] or "Transaction bancaire"
            d_date = str(tx.get("date", ""))
            classe = compte[0]

            if debit > ZERO and credit > ZERO:
                # Cas ambigu : on retient le flux net, sens majoritaire
                if debit != credit:
                    _count("nb_ambigues")
                    if debit > credit:
                        debit, credit = q2(debit - credit), ZERO
                    else:
                        debit, credit = ZERO, q2(credit - debit)
                else:
                    logger.warning("Transaction soldée D=C ignorée (id=%s)", tx.get("id"))
                    _reject(tx, "nb_soulees", "débit et crédit égaux (opération soldée)")
                    continue

            if debit > ZERO and credit == ZERO:
                # Dépense
                if tva_included and classe in ("6", "7") and float(tva_rate) > 0:
                    rate = self._normalize_rate(tva_rate)
                    ht = q2(debit / (Decimal("1") + Decimal(rate) / Decimal("100")))
                    tva = q2(debit - ht)
                    lines = [
                        Line(compte=compte, libelle=libelle, montant=ht, sens="D"),
                        Line(compte=TVA_DEDUCTIBLE_ACCOUNTS.get(rate, TVA_DEDUCTIBLE_DEFAULT),
                             libelle=f"TVA déductible {rate}%", montant=tva, sens="D"),
                        Line(compte=self.BANK_ACCOUNT, libelle=libelle, montant=debit, sens="C"),
                    ]
                else:
                    lines = [
                        Line(compte=compte, libelle=libelle, montant=debit, sens="D"),
                        Line(compte=self.BANK_ACCOUNT, libelle=libelle, montant=debit, sens="C"),
                    ]
            elif credit > ZERO and debit == ZERO:
                # Recette
                if tva_included and classe in ("6", "7") and float(tva_rate) > 0:
                    rate = self._normalize_rate(tva_rate)
                    ht = q2(credit / (Decimal("1") + Decimal(rate) / Decimal("100")))
                    tva = q2(credit - ht)
                    lines = [
                        Line(compte=self.BANK_ACCOUNT, libelle=libelle, montant=credit, sens="D"),
                        Line(compte=compte, libelle=libelle, montant=ht, sens="C"),
                        Line(compte=TVA_COLLECTEE_ACCOUNTS.get(rate, "44571"),
                             libelle=f"TVA collectée {rate}%", montant=tva, sens="C"),
                    ]
                else:
                    lines = [
                        Line(compte=self.BANK_ACCOUNT, libelle=libelle, montant=credit, sens="D"),
                        Line(compte=compte, libelle=libelle, montant=credit, sens="C"),
                    ]
            else:
                logger.warning("Transaction ignorée (débit/crédit invalides) : id=%s", tx.get("id"))
                _reject(tx, "nb_ignorees", "montant nul ou invalide")
                continue

            entries.append(self.add_lines(lines, date=d_date, libelle=libelle,
                                          piece=str(tx.get("piece", "")) or f"CSV-{tx.get('id', self._counter)}"))
            _count("nb_ecritures")
        logger.info("%d écriture(s) générée(s) depuis les transactions bancaires | stats=%s",
                    len(entries), self.import_stats)
        return entries

    # ------------------------------------------------------------------
    @staticmethod
    def _normalize_rate(rate) -> str:
        r = Decimal(str(rate)).normalize()
        key = f"{r:.1f}" if r == r.to_integral_value() else str(r)
        # formes canoniques attendues
        canon = {
            "0": "0.0", "0.0": "0.0",
            "2.1": "2.1", "5.5": "5.5",
            "10": "10.0", "10.0": "10.0",
            "20": "20.0", "20.0": "20.0",
        }
        k = canon.get(key) or canon.get(str(r))
        if k is None:
            raise ValueError(f"Taux de TVA non supporté : {rate!r} (attendu 0 / 2.1 / 5.5 / 10 / 20)")
        return k

    def tva_account_for_rate(self, rate, deductible: bool = True) -> str:
        """Retourne le compte TVA associé à un taux (règle AICOUNTING)."""
        r = self._normalize_rate(rate)
        if deductible:
            return TVA_DEDUCTIBLE_ACCOUNTS.get(r, TVA_DEDUCTIBLE_DEFAULT)
        return TVA_COLLECTEE_ACCOUNTS.get(r, TVA_RATE_TO_ACCOUNT.get(r, "44571"))

    # ------------------------------------------------------------------
    # Balance Générale
    # ------------------------------------------------------------------
    def generate_balance(self) -> dict:
        """
        Retourne la Balance Générale :
        {
          "rows": [{compte, libelle, debit_total, credit_total,
                    debit_solde|credit_solde}, ...],
          "total_debit", "total_credit",
          "total_debit_solde", "total_credit_solde",
          "balanced": True
        }
        Triée par numéro de compte. Garanti Σdébits soldes == Σcrédits soldes.
        """
        moves: dict[str, dict] = {}
        for e in self.entries:
            for l in e.lines:
                m = moves.setdefault(l.compte, {"debit": ZERO, "credit": ZERO})
                m["debit"] += l.montant if l.sens == "D" else ZERO
                m["credit"] += l.montant if l.sens == "C" else ZERO

        rows = []
        tot_d = tot_c = tot_ds = tot_cs = ZERO
        for compte in sorted(moves):
            d, c = q2(moves[compte]["debit"]), q2(moves[compte]["credit"])
            if d >= c:
                ds, cs = q2(d - c), ZERO
            else:
                ds, cs = ZERO, q2(c - d)
            tot_d += d
            tot_c += c
            tot_ds += ds
            tot_cs += cs
            rows.append({
                "compte": compte,
                "libelle": account_label(compte),
                "debit_total": str(d),
                "credit_total": str(c),
                "debit_solde": str(ds),
                "credit_solde": str(cs),
            })

        balanced = (tot_d == tot_c) and (q2(tot_ds) == q2(tot_cs))
        if not balanced:  # ne devrait JAMAIS arriver (contrôle à l'insertion)
            logger.error("Balance déséquilibrée détectée ! D=%s C=%s", tot_d, tot_c)
        return {
            "rows": rows,
            "total_debit": str(q2(tot_d)),
            "total_credit": str(q2(tot_c)),
            "total_debit_solde": str(q2(tot_ds)),
            "total_credit_solde": str(q2(tot_cs)),
            "balanced": balanced,
        }

    # ------------------------------------------------------------------
    # Soldes par compte (pour les états financiers)
    # ------------------------------------------------------------------
    def account_balances(self) -> dict[str, Decimal]:
        """Solde naturel par compte : positif = débiteur, négatif = créditeur."""
        bal: dict[str, Decimal] = {}
        for e in self.entries:
            for l in e.lines:
                delta = l.montant if l.sens == "D" else -l.montant
                bal[l.compte] = bal.get(l.compte, ZERO) + delta
        return {k: q2(v) for k, v in bal.items()}

    def class_totals(self) -> dict[str, Decimal]:
        """Somme des soldes naturels par classe (1 à 7)."""
        totals: dict[str, Decimal] = {}
        for compte, solde in self.account_balances().items():
            totals[compte[0]] = q2(totals.get(compte[0], ZERO) + solde)
        return totals

    def general_ledger(self, compte: Optional[str] = None) -> list[dict]:
        """Grand livre (detail des mouvements), filtrable par compte."""
        rows: list[dict] = []
        for e in self.entries:
            for l in e.lines:
                if compte and l.compte != compte and not l.compte.startswith(compte):
                    continue
                rows.append({
                    "date": e.date,
                    "piece": e.piece,
                    "numero_ecriture": e.numero,
                    "compte": l.compte,
                    "libelle_ecriture": e.libelle,
                    "sens": l.sens,
                    "montant": str(l.montant),
                })
        return sorted(rows, key=lambda r: (r["compte"], r["date"], r["numero_ecriture"]))

    def reset(self) -> None:
        """Vide toutes les écritures (tests / nouvelle année)."""
        self.entries.clear()
        self._counter = 0

    # ------------------------------------------------------------------
    # Réhydratation depuis la base de données (startup)
    # ------------------------------------------------------------------
    def hydrate(self, rows: list[dict]) -> int:
        """Reconstruit le journal depuis des lignes issues de la base.

        `rows` : liste produite par DatabaseService.load_entries() — dicts
        {numero?, date, piece, libelle, lines:[{compte,libelle,sens,montant}]}.
        Les montants (chaînes ou nombres) sont convertis via Decimal(str(...))
        puis arrondis ROUND_HALF_UP au centime (q2) — jamais de float.

        Contrôle partie double : une écriture dont ΣDébits != ΣCrédits est
        IGNOREE (logger.warning), jamais insérée. Le compteur interne suit le
        max des numeros réhydratés pour garantir l'unicité des nouvelles
        écritures.

        Retourne le nombre d'écritures effectivement réhydratées.
        """
        count = 0
        max_numero = self._counter
        for row in rows:
            raw_lines = row.get("lines") or []
            try:
                lines = [
                    Line(
                        compte=str(l.get("compte", "")).strip(),
                        libelle=str(l.get("libelle", "") or ""),
                        montant=q2(l.get("montant", 0)),
                        sens=str(l.get("sens", "")).strip().upper(),
                    )
                    for l in raw_lines
                ]
            except (ValueError, ArithmeticError) as exc:
                logger.warning("Écriture de la base ignorée (ligne invalide) : %s", exc)
                continue
            if not lines:
                logger.warning("Écriture '%s' ignorée : aucune ligne.",
                               row.get("piece") or row.get("libelle") or "?")
                continue
            entry = JournalEntry(
                numero=int(row.get("numero") or (self._counter + 1)),
                date=str(row.get("date", "")) or date_type.today().isoformat(),
                piece=str(row.get("piece", "")) or f"PCG-{count + 1:06d}",
                libelle=str(row.get("libelle", "")) or "Écriture réhydratée",
                lines=lines,
            )
            if not entry.is_balanced():
                logger.warning(
                    "Écriture #%s (%s) déséquilibrée réhydratée — ignorée : "
                    "ΣD=%s != ΣC=%s",
                    entry.numero, entry.libelle, entry.total_debit, entry.total_credit,
                )
                continue
            self.entries.append(entry)
            max_numero = max(max_numero, entry.numero)
            count += 1
        self._counter = max_numero
        if count:
            logger.info("Moteur réhydraté : %d écriture(s) restaurée(s) depuis la base", count)
        return count
