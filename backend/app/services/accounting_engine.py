"""
AICOUNTING - Moteur de comptabilité en partie double (Phase 2 - Backend)
=========================================================================

Moteur DÉTERMINISTE pur : aucune intervention de LLM.
- Écritures en partie double strictes (ΣDébits == ΣCrédits)
- Calcul automatique de la TVA française (20%, 10%, 5.5%, 2.1%)
  avec imputation sur les comptes PCG 44566 / 44571 / 44572 / 44573
- Génération de la Balance Générale (compte -> {libelle, debit, credit, solde})

Tous les montants sont manipulés via ``decimal.Decimal`` (JAMAIS de float)
et arrondis au centime avec ROUND_HALF_UP (règle comptable usuelle).
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Dict, List, Optional

logger = logging.getLogger("aiccounting.accounting_engine")

# ---------------------------------------------------------------------------
# Constantes PCG
# ---------------------------------------------------------------------------

ZERO = Decimal("0.00")
CENTIME = Decimal("0.01")

#: Taux de TVA français légaux -> compte PCG de TVA collectée/déductible
TVA_RATE_TO_ACCOUNT: Dict[Decimal, str] = {
    Decimal("0.200"): "44566",  # TVA normale 20%   -> 44566 TVA due (collectée) / déductible biens & services courants
    Decimal("0.100"): "44571",  # TVA intermédiaire 10% -> 44571
    Decimal("0.055"): "44572",  # TVA réduite 5,5%      -> 44572
    Decimal("0.021"): "44573",  # TVA particulier 2,1%  -> 44573 (sur marge / TABAC)
}

#: Libellés PCG indicatifs pour les comptes de TVA
TVA_ACCOUNT_LABELS: Dict[str, str] = {
    "44566": "TVA due à 20,00 % (44566)",
    "44571": "TVA déductible sur autres biens et services à 10,00 % (44571)",
    "44572": "TVA déductible sur autres biens et services à 5,50 % (44572)",
    "44573": "TVA déductible sur autres biens et services à 2,10 % (44573)",
}


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class AccountingError(Exception):
    """Erreur métier du moteur comptable (déséquilibre, montant invalide...)."""


class InvalidAmountError(AccountingError):
    """Montant nul, négatif ou non numérique."""


class UnbalancedEntryError(AccountingError):
    """Écriture dont ΣDébits != ΣCrédits (violation partie double)."""


# ---------------------------------------------------------------------------
# Structures de données
# ---------------------------------------------------------------------------


def _to_decimal(value, field_name: str = "montant", *, money: bool = True) -> Decimal:
    """Convertit n'importe quelle valeur en Decimal.

    ``money=True``  -> arrondi au centime (ROUND_HALF_UP, règle comptable).
    ``money=False`` -> précision conservée (utilisé pour les taux de TVA,
                      ex. 5.5% = 0.055 qui ne doit PAS être arrondi à 0.06).

    Les floats sont convertis via ``str()`` pour éviter toute erreur de
    représentation binaire (0.1 + 0.2 != 0.3).
    """
    if isinstance(value, Decimal):
        dec = value
    elif isinstance(value, int):
        dec = Decimal(value)
    elif isinstance(value, str):
        try:
            dec = Decimal(value.strip().replace(",", "."))
        except (InvalidOperation, ValueError) as exc:
            raise InvalidAmountError(f"Valeur non numérique pour {field_name}: {value!r}") from exc
    elif isinstance(value, float):
        # Conversion via str() : jamais d'arithmétique binaire directe.
        logger.warning("Float détecté pour %s (%r) - conversion Decimal via str()", field_name, value)
        dec = Decimal(str(value))
    else:
        raise InvalidAmountError(f"Type non supporté pour {field_name}: {type(value).__name__}")

    if money:
        return dec.quantize(CENTIME, rounding=ROUND_HALF_UP)
    return dec


@dataclass
class JournalLine:
    """Une ligne d'écriture comptable (débit OU crédit)."""

    account: str
    label: str
    debit: Decimal = ZERO
    credit: Decimal = ZERO

    def __post_init__(self) -> None:
        if not self.account or not str(self.account).strip():
            raise AccountingError("Le numéro de compte est obligatoire.")
        self.account = str(self.account).strip()
        self.debit = _to_decimal(self.debit, f"débit compte {self.account}")
        self.credit = _to_decimal(self.credit, f"crédit compte {self.account}")
        if self.debit < ZERO or self.credit < ZERO:
            raise InvalidAmountError(
                f"Compte {self.account}: les montants débit/crédit doivent être positifs."
            )
        if self.debit == ZERO and self.credit == ZERO:
            raise InvalidAmountError(f"Compte {self.account}: ligne à zéro interdite.")
        if self.debit > ZERO and self.credit > ZERO:
            raise AccountingError(
                f"Compte {self.account}: un débit ET un crédit simultanés sont interdits "
                "dans une écriture simple."
            )

    @property
    def amount(self) -> Decimal:
        return self.debit if self.debit > ZERO else self.credit

    def to_dict(self) -> dict:
        return {
            "compte": self.account,
            "libelle": self.label,
            "debit": str(self.debit),
            "credit": str(self.credit),
        }


@dataclass
class JournalEntry:
    """Écriture comptable complète (ensemble de lignes équilibrées)."""

    entry_id: str
    journal_code: str
    entry_number: int
    entry_date: date
    label: str
    piece_ref: str = ""
    piece_date: Optional[date] = None
    lines: List[JournalLine] = field(default_factory=list)

    @property
    def total_debit(self) -> Decimal:
        return sum((l.debit for l in self.lines), ZERO)

    @property
    def total_credit(self) -> Decimal:
        return sum((l.credit for l in self.lines), ZERO)

    def to_dict(self) -> dict:
        return {
            "id": self.entry_id,
            "journal_code": self.journal_code,
            "ecriture_num": self.entry_number,
            "date": self.entry_date.isoformat(),
            "label": self.label,
            "piece_ref": self.piece_ref,
            "total_debit": str(self.total_debit),
            "total_credit": str(self.total_credit),
            "lines": [l.to_dict() for l in self.lines],
        }


# ---------------------------------------------------------------------------
# Moteur principal
# ---------------------------------------------------------------------------


class AccountingEngine:
    """Moteur déterministe de partie double.

    Usage typique::

        engine = AccountingEngine()
        entries = engine.create_double_entry("625100", "401100", Decimal("120.00"), tva_rate=Decimal("0.20"))
        balance = engine.generate_balance()
    """

    def __init__(self, company_name: str = "Entreprise") -> None:
        self.company_name = company_name
        self.entries: List[JournalEntry] = []
        self.account_labels: Dict[str, str] = {}
        self._entry_counter: int = 0
        self._lock = threading.Lock()
        logger.info("AccountingEngine initialisé (société=%s)", company_name)

    # ----------------------------- Utilitaires -----------------------------

    def register_account(self, account: str, label: str) -> None:
        """Enregistre le libellé PCG d'un compte (pour la balance et le FEC)."""
        self.account_labels[str(account).strip()] = label
        logger.debug("Compte enregistré: %s -> %s", account, label)

    def _next_entry_number(self) -> int:
        self._entry_counter += 1
        return self._entry_counter

    # ------------------------- Écriture en partie double -------------------

    def create_double_entry(
        self,
        debit_account: str,
        credit_account: str,
        amount: Decimal,
        *,
        label: str = "",
        entry_date: Optional[date] = None,
        journal_code: str = "BQ",
        piece_ref: str = "",
        tva_rate: Optional[Decimal] = None,
        tva_included: bool = False,
    ) -> List[JournalLine]:
        """Crée une écriture en partie double HT + (optionnellement) TVA.

        Args:
            debit_account:   compte débité (ex. "625100" - Voyages & déplacements)
            credit_account:  compte crédité (ex. "401100" - Fournisseurs)
            amount:          montant. Si ``tva_included=True`` => TTC, sinon HT.
            tva_rate:        taux de TVA (Decimal("0.20"), "0.10", "0.055", "0.021").
                             Si fourni, la ligne de TVA est imputée automatiquement
                             sur le compte PCG correspondant (44566/44571/44572/44573).
            tva_included:    le montant passé est TTC -> on en extrait la TVA.

        Returns:
            Les lignes de l'écriture créée.

        Raises:
            InvalidAmountError:  montant <= 0 ou non numérique.
            AccountingError:     taux de TVA non standard.
            UnbalancedEntryError: si ΣDébits != ΣCrédits après construction
                                  (garde-fou final, ne doit jamais arriver).
        """
        amount = _to_decimal(amount, "montant")
        if amount <= ZERO:
            raise InvalidAmountError(f"Le montant doit être strictement positif (reçu: {amount}).")

        entry_date = entry_date or date.today()
        label = label or f"Écriture {debit_account} / {credit_account}"

        lines: List[JournalLine] = []

        if tva_rate is not None:
            tva_rate = _to_decimal(tva_rate, "taux tva", money=False)
            tva_account = self._resolve_tva_account(tva_rate)

            if tva_included:
                # Montant TTC fourni -> extraction de la TVA (soustraction exacte)
                ttc = amount
                ht = (ttc / (Decimal("1") + tva_rate)).quantize(CENTIME, rounding=ROUND_HALF_UP)
                tva = ttc - ht  # garantit HT + TVA == TTC exactement
            else:
                # Montant HT fourni -> TVA calculée
                ht = amount
                tva = (ht * tva_rate).quantize(CENTIME, rounding=ROUND_HALF_UP)

            if ht <= ZERO:
                raise InvalidAmountError("Montant HT nul après extraction de TVA.")

            # Débit du compte de charge (HT) + débit TVA déductible...
            # NB: ici on suit la convention "debit_account = charge".
            # Pour une VENTE (TVA collectée), passer tva_collectee=True via create_sale_entry.
            lines.append(JournalLine(debit_account, label, debit=ht))
            lines.append(
                JournalLine(
                    tva_account,
                    TVA_ACCOUNT_LABELS.get(tva_account, f"TVA ({tva_rate:%})"),
                    debit=tva,
                )
            )
            total_ttc = ht + tva
            lines.append(JournalLine(credit_account, label, credit=total_ttc))
            logger.info(
                "Écriture ACHAT: %s débit %.2f + %s débit %.2f (TVA %.1f%%) / %s crédit %.2f",
                debit_account, ht, tva_account, tva, tva_rate * 100, credit_account, total_ttc,
            )
        else:
            lines.append(JournalLine(debit_account, label, debit=amount))
            lines.append(JournalLine(credit_account, label, credit=amount))
            logger.info(
                "Écriture simple: %s débit %.2f / %s crédit %.2f",
                debit_account, amount, credit_account, amount,
            )

        return self._commit_entry(lines, label=label, entry_date=entry_date,
                                  journal_code=journal_code, piece_ref=piece_ref)

    def create_sale_entry(
        self,
        debit_account: str,
        credit_account: str,
        amount: Decimal,
        *,
        tva_rate: Decimal,
        tva_included: bool = False,
        label: str = "",
        entry_date: Optional[date] = None,
        journal_code: str = "VT",
        piece_ref: str = "",
    ) -> List[JournalLine]:
        """Écriture de VENTE : client débité du TTC, produit crédité du HT,
        TVA collectée portée au crédit du compte 445xx."""
        amount = _to_decimal(amount, "montant")
        if amount <= ZERO:
            raise InvalidAmountError(f"Le montant doit être strictement positif (reçu: {amount}).")

        tva_rate = _to_decimal(tva_rate, "taux tva", money=False)
        tva_account = self._resolve_tva_account(tva_rate)
        entry_date = entry_date or date.today()
        label = label or f"Vente {credit_account} / {debit_account}"

        if tva_included:
            ttc = amount
            ht = (ttc / (Decimal("1") + tva_rate)).quantize(CENTIME, rounding=ROUND_HALF_UP)
            tva = ttc - ht
        else:
            ht = amount
            tva = (ht * tva_rate).quantize(CENTIME, rounding=ROUND_HALF_UP)

        lines = [
            JournalLine(debit_account, label, debit=ht + tva),          # Client (411...) débité du TTC
            JournalLine(credit_account, label, credit=ht),              # Produit (7...) crédité du HT
            JournalLine(tva_account, TVA_ACCOUNT_LABELS.get(tva_account, "TVA collectée"), credit=tva),
        ]
        logger.info(
            "Écriture VENTE: %s débit %.2f / %s crédit %.2f + %s crédit %.2f (TVA %.1f%%)",
            debit_account, ht + tva, credit_account, ht, tva_account, tva, tva_rate * 100,
        )
        return self._commit_entry(lines, label=label, entry_date=entry_date,
                                  journal_code=journal_code, piece_ref=piece_ref)

    def add_custom_entry(
        self,
        lines: List[JournalLine],
        *,
        label: str,
        entry_date: Optional[date] = None,
        journal_code: str = "OD",
        piece_ref: str = "",
    ) -> JournalEntry:
        """Écriture multi-lignes libre (OD). Vérification d'équilibre stricte."""
        if len(lines) < 2:
            raise AccountingError("Une écriture doit comporter au moins 2 lignes.")
        return self._commit_entry(list(lines), label=label, entry_date=entry_date or date.today(),
                                  journal_code=journal_code, piece_ref=piece_ref)

    # ----------------------------- Interne ---------------------------------

    def _resolve_tva_account(self, tva_rate: Decimal) -> str:
        """Retourne le compte PCG de TVA correspondant au taux, sinon erreur.

        Tolérance de saisie : le taux peut être fourni en fraction (0.20)
        ou en pourcentage (20 / "20%") — les deux sont normalisés.
        """
        normalized = tva_rate.normalize()
        # Si l'utilisateur a saisi un pourcentage (>1), on le convertit en fraction
        if normalized > Decimal("1"):
            normalized = (normalized / Decimal("100")).normalize()

        for rate, account in TVA_RATE_TO_ACCOUNT.items():
            if normalized == rate.normalize():
                return account
        supported = ", ".join(f"{r * 100}%" for r in TVA_RATE_TO_ACCOUNT)
        raise AccountingError(
            f"Taux de TVA non standard: {tva_rate}. Taux légaux supportés: {supported}."
        )

    def _commit_entry(
        self,
        lines: List[JournalLine],
        *,
        label: str,
        entry_date: date,
        journal_code: str,
        piece_ref: str,
    ) -> List[JournalLine]:
        """Valide l'équilibre (ΣDéb == ΣCred) puis persiste l'écriture en mémoire."""
        total_debit = sum((l.debit for l in lines), ZERO)
        total_credit = sum((l.credit for l in lines), ZERO)

        if total_debit != total_credit:
            diff = total_debit - total_credit
            logger.error(
                "ÉCRITURE DÉSÉQUILIBRÉE rejetée: ΣDéb=%.2f != ΣCred=%.2f (écart %.2f) - %s",
                total_debit, total_credit, diff, label,
            )
            raise UnbalancedEntryError(
                f"Violation de la partie double: ΣDébits={total_debit} != ΣCrédits={total_credit} "
                f"(écart: {diff} EUR)."
            )

        with self._lock:
            number = self._next_entry_number()
            entry = JournalEntry(
                entry_id=f"E{number:08d}",
                journal_code=journal_code,
                entry_number=number,
                entry_date=entry_date,
                label=label,
                piece_ref=piece_ref,
                lines=lines,
            )
            self.entries.append(entry)

        logger.debug("Écriture #%d validée et équilibrée (%.2f EUR, %d lignes)",
                     number, total_debit, len(lines))
        return lines

    # ------------------------------ Balance --------------------------------

    def generate_balance(self) -> Dict[str, Dict[str, str]]:
        """Retourne la Balance Générale: {compte: {libelle, debit, credit, solde_debiteur, solde_crediteur}}.

        Conformément au PCG, la balance présente les totaux débiteurs/créditeurs
        ainsi que les soldes (jamais les deux colonnes de solde remplies).
        """
        totals: Dict[str, Dict[str, Decimal]] = {}
        for entry in self.entries:
            for line in entry.lines:
                bucket = totals.setdefault(
                    line.account, {"debit": ZERO, "credit": ZERO}
                )
                bucket["debit"] += line.debit
                bucket["credit"] += line.credit

        balance: Dict[str, Dict[str, str]] = {}
        grand_debit = ZERO
        grand_credit = ZERO

        for account in sorted(totals.keys()):
            d = totals[account]["debit"]
            c = totals[account]["credit"]
            solde = d - c
            balance[account] = {
                "libelle": self.account_labels.get(account, ""),
                "debit_total": str(d),
                "credit_total": str(c),
                "solde_debiteur": str(solde) if solde > ZERO else "0.00",
                "solde_crediteur": str(-solde) if solde < ZERO else "0.00",
            }
            grand_debit += d
            grand_credit += c

        # Contrôle de cohérence global (toujours vrai par construction)
        if grand_debit != grand_credit:
            logger.critical(
                "INCOHÉRENCE MAJEURE balance: ΣDéb=%.2f != ΣCred=%.2f", grand_debit, grand_credit
            )
            raise UnbalancedEntryError("La Balance Générale n'est pas équilibrée.")

        logger.info(
            "Balance Générale générée: %d comptes, Σ=%.2f EUR, %d écritures",
            len(balance), grand_debit, len(self.entries),
        )
        return balance

    # --------------------------- Accès pour FEC ----------------------------

    def get_all_lines(self) -> List[tuple]:
        """Retourne [(entry, line), ...] dans l'ordre chronologique des écritures.

        Utilisé par ``fec_generator`` pour produire le FEC.
        """
        ordered = sorted(self.entries, key=lambda e: (e.entry_date, e.entry_number))
        return [(entry, line) for entry in ordered for line in entry.lines]

    def reset(self) -> None:
        """Purge toutes les écritures (utile pour les tests)."""
        with self._lock:
            self.entries.clear()
            self._entry_counter = 0
        logger.info("AccountingEngine réinitialisé.")


# ---------------------------------------------------------------------------
# Instance singleton partagée (route FastAPI / moteur applicatif)
# ---------------------------------------------------------------------------

_engine_instance: Optional[AccountingEngine] = None


def get_engine(company_name: str = "Entreprise") -> AccountingEngine:
    """Retourne (crée à la demande) l'instance singleton du moteur."""
    global _engine_instance
    if _engine_instance is None:
        _engine_instance = AccountingEngine(company_name=company_name)
    return _engine_instance
