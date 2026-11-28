"""
AICOUNTING - Générateur de FEC (Fichier des Écritures Comptables)
=================================================================

Format officiel DGFiP (BOI-CF-COM-20-20-10 n°130 et suivants) :

- Fichier texte, séparateur : TABULATION (\\t)
- Fin de ligne : CRLF (\\r\\n) recommandé ; LF accepté
- Encodage : UTF-8 avec BOM (obligatoire pour Excel en français)
- 17 colonnes obligatoires, dans l'ordre exact :
    JournalCode | JournalLib | EcritureNum | EcritureDate | CompteNum |
    CompteLib | CompAuxNum | CompAuxLib | PieceRef | PieceDate |
    EcritureLib | Debit | Credit | EcritureLet | DateLet | ValidDate |
    Montantdevise | Idevise
  (NB : la documentation DGFiP compte 17 champs "métier" ; le BOM + l'en-tête
   sont ajoutés par ce générateur. Les montants utilisent le point comme
   séparateur décimal, 2 décimales, sans millier.)

Sources acceptées par ``generate_fec`` :
- Liste de tuples (JournalEntry, JournalLine) issus de AccountingEngine.get_all_lines()
- Liste de dicts normalisés {journal_code, ecriture_num, date, compte, ...}
- Liste d'objets Transaction (dicts/row Prisma) : conversion heuristique
  en écritures en partie double (banque débitée/créditée).
"""

from __future__ import annotations

import logging
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Iterable, List, Sequence

logger = logging.getLogger("aiccounting.fec_generator")

# ---------------------------------------------------------------------------
# Constantes du format DGFiP
# ---------------------------------------------------------------------------

#: En-tête EXACT et ordonné des colonnes du FEC (norme DGFiP)
FEC_COLUMNS: Sequence[str] = (
    "JournalCode",
    "JournalLib",
    "EcritureNum",
    "EcritureDate",
    "CompteNum",
    "CompteLib",
    "CompAuxNum",
    "CompAuxLib",
    "PieceRef",
    "PieceDate",
    "EcritureLib",
    "Debit",
    "Credit",
    "EcritureLet",
    "DateLet",
    "ValidDate",
    "Montantdevise",
    "Idevise",
)

SEPARATOR = "\t"
LINE_ENDING = "\r\n"
BOM_UTF8 = "\ufeff"  # BOM obligatoire pour Excel FR

ZERO = Decimal("0.00")

#: Libellés standards des journaux comptables usuels
JOURNAL_LABELS = {
    "AC": "Journal des achats",
    "VT": "Journal des ventes",
    "BQ": "Journal de banque",
    "CA": "Journal de caisse",
    "OD": "Journal des opérations diverses",
    "AI": "Journal des à-nouveaux",
}


class FECError(RuntimeError):
    """Erreur de génération FEC (données invalides / non conformes)."""


# ---------------------------------------------------------------------------
# Helpers de normalisation
# ---------------------------------------------------------------------------


def _fec_date(value) -> str:
    """Formate une date au format FEC : AAAAMMJJ (8 chiffres, sans séparateur)."""
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%Y%m%d")
    if isinstance(value, date):
        return value.strftime("%Y%m%d")
    if isinstance(value, str):
        text = value.strip()
        for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S", "%d/%m/%Y", "%Y%m%d"):
            try:
                return datetime.strptime(text[: len("YYYY-MM-DD")] if fmt != "%Y%m%d" else text,
                                         fmt if fmt != "%Y%m%d" else "%Y%m%d").strftime("%Y%m%d")
            except ValueError:
                continue
        # ISO complet avec timezone
        try:
            return datetime.fromisoformat(text.replace("Z", "+00:00")).strftime("%Y%m%d")
        except ValueError as exc:
            raise FECError(f"Date illisible pour le FEC: {value!r}") from exc
    raise FECError(f"Type de date non supporté: {type(value).__name__}")


def _fec_amount(value) -> str:
    """Formate un montant FEC : Décimal, point, 2 décimales, jamais de float brut."""
    if value is None or value == "":
        return "0.00"
    if isinstance(value, Decimal):
        dec = value
    elif isinstance(value, int):
        dec = Decimal(value)
    elif isinstance(value, str):
        try:
            dec = Decimal(value.strip().replace(",", "."))
        except InvalidOperation as exc:
            raise FECError(f"Montant non numérique dans le FEC: {value!r}") from exc
    elif isinstance(value, float):
        logger.warning("Float %r converti en Decimal via str() pour le FEC.", value)
        dec = Decimal(str(value))
    else:
        raise FECError(f"Type de montant non supporté: {type(value).__name__}")
    return str(dec.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _clean_cell(value) -> str:
    """Assainit une cellule : pas de tabulation ni de saut de ligne internes."""
    if value is None:
        return ""
    return str(value).replace("\t", " ").replace("\r", " ").replace("\n", " ").strip()


# ---------------------------------------------------------------------------
# Générateur
# ---------------------------------------------------------------------------


class FECGenerator:
    """Générateur de Fichier des Écritures Comptables conforme DGFiP."""

    def __init__(self, company_name: str = "Entreprise") -> None:
        self.company_name = company_name

    # --------------------------- API principale ----------------------------

    def generate_fec(self, transactions: list) -> bytes:
        """Génère le contenu binaire complet du fichier FEC.

        Args:
            transactions : liste d'écritures. Formats acceptés :
                - tuples (JournalEntry, JournalLine) [AccountingEngine]
                - dicts normalisés (clés ci-dessous)
                - dicts Transaction bruts ({date, description, amount, category})

        Returns:
            bytes : fichier encodé UTF-8 avec BOM, lignes CRLF, colonnes TAB.

        Raises:
            FECError : si les données ne peuvent pas être converties en
                       écritures comptables exploitables.
        """
        rows = self._build_rows(transactions)
        lines: List[str] = [SEPARATOR.join(FEC_COLUMNS)]
        lines.extend(SEPARATOR.join(row) for row in rows)

        content = BOM_UTF8 + LINE_ENDING.join(lines) + LINE_ENDING
        payload = content.encode("utf-8")

        logger.info(
            "FEC généré: %d lignes d'écritures, %d octets (UTF-8 + BOM, société=%s)",
            len(rows), len(payload), self.company_name,
        )
        return payload

    # --------------------------- Construction ------------------------------

    def _build_rows(self, transactions: list) -> List[List[str]]:
        if transactions is None:
            raise FECError("Liste de transactions vide/None.")

        rows: List[List[str]] = []
        for index, item in enumerate(transactions, start=1):
            for fields in self._normalize_item(item, fallback_number=index):
                rows.append(fields)

        if not rows:
            logger.warning("Aucune écriture à exporter dans le FEC.")
        return rows

    def _normalize_item(self, item, fallback_number: int) -> List[List[str]]:
        """Convertit un élément hétérogène en une ou plusieurs lignes FEC."""
        # Cas 1 : tuple (entry, line) de AccountingEngine
        if isinstance(item, tuple) and len(item) == 2 and hasattr(item[1], "account"):
            entry, line = item
            return [self._row_from_engine_line(entry, line)]

        # Cas 2 : objet avec attributs .lines (JournalEntry seul)
        if hasattr(item, "lines") and hasattr(item, "entry_number"):
            return [self._row_from_engine_line(item, ln) for ln in item.lines]

        # Cas 3 : dict
        if isinstance(item, dict):
            # Dict déjà normalisé ("ligne FEC")
            if "CompteNum" in item or "compte" in item:
                return [self._row_from_dict(item, fallback_number)]
            # Dict Transaction brute -> écriture double banque/contrepartie
            if "amount" in item or "montant" in item:
                return self._rows_from_raw_transaction(item, fallback_number)

        raise FECError(f"Élément non reconnu pour le FEC à l'index {fallback_number}: {type(item).__name__}")

    # --------------------------- Lignes FEC --------------------------------

    def _base_row(self) -> dict:
        return {col: "" for col in FEC_COLUMNS}

    def _finalize(self, data: dict) -> List[str]:
        data["Debit"] = _fec_amount(data.get("Debit"))
        data["Credit"] = _fec_amount(data.get("Credit"))
        debit = Decimal(data["Debit"])
        credit = Decimal(data["Credit"])
        if debit < ZERO or credit < ZERO:
            raise FECError("Montants négatifs interdits dans un FEC (utiliser sens Débit/Crédit).")
        if debit > ZERO and credit > ZERO:
            raise FECError("Une ligne FEC ne peut porter simultanément un débit ET un crédit.")
        # Montantdevise = contre-valeur dans la devise de l'écriture (EUR ici)
        data["Montantdevise"] = data["Debit"] if debit > ZERO else data["Credit"]
        if not data.get("ValidDate"):
            data["ValidDate"] = data.get("EcritureDate", "")
        return [_clean_cell(data[col]) for col in FEC_COLUMNS]

    def _row_from_engine_line(self, entry, line) -> List[str]:
        data = self._base_row()
        jcode = getattr(entry, "journal_code", "OD")
        data["JournalCode"] = jcode
        data["JournalLib"] = JOURNAL_LABELS.get(jcode, f"Journal {jcode}")
        data["EcritureNum"] = str(getattr(entry, "entry_number", 0))
        data["EcritureDate"] = _fec_date(getattr(entry, "entry_date", None))
        data["CompteNum"] = line.account
        data["CompteLib"] = getattr(line, "label", "") or ""
        data["PieceRef"] = getattr(entry, "piece_ref", "") or ""
        data["PieceDate"] = _fec_date(getattr(entry, "piece_date", None) or getattr(entry, "entry_date", None))
        data["EcritureLib"] = getattr(entry, "label", "") or ""
        data["Debit"] = line.debit
        data["Credit"] = line.credit
        data["EcritureLet"] = ""
        data["DateLet"] = ""
        data["ValidDate"] = _fec_date(getattr(entry, "entry_date", None))
        data["Idevise"] = "EUR"
        return self._finalize(data)

    def _row_from_dict(self, d: dict, fallback_number: int) -> List[str]:
        def pick(*keys, default=""):
            for k in keys:
                if k in d and d[k] not in (None, ""):
                    return d[k]
            return default

        data = self._base_row()
        jcode = str(pick("JournalCode", "journal_code", default="OD"))
        data["JournalCode"] = jcode
        data["JournalLib"] = str(pick("JournalLib", "journal_lib",
                                      default=JOURNAL_LABELS.get(jcode, f"Journal {jcode}")))
        data["EcritureNum"] = str(pick("EcritureNum", "ecriture_num", "entry_number",
                                       default=fallback_number))
        data["EcritureDate"] = _fec_date(pick("EcritureDate", "date", "entry_date"))
        data["CompteNum"] = str(pick("CompteNum", "compte", "account", default=""))
        data["CompteLib"] = str(pick("CompteLib", "compte_lib", "account_label", default=""))
        data["CompAuxNum"] = str(pick("CompAuxNum", "comp_aux_num", default=""))
        data["CompAuxLib"] = str(pick("CompAuxLib", "comp_aux_lib", default=""))
        data["PieceRef"] = str(pick("PieceRef", "piece_ref", default=""))
        data["PieceDate"] = _fec_date(pick("PieceDate", "piece_date", None))
        data["EcritureLib"] = str(pick("EcritureLib", "label", "description", default=""))
        data["Debit"] = pick("Debit", "debit", default="0.00")
        data["Credit"] = pick("Credit", "credit", default="0.00")
        data["EcritureLet"] = str(pick("EcritureLet", "ecriture_let", default=""))
        data["DateLet"] = _fec_date(pick("DateLet", "date_let", None))
        data["ValidDate"] = _fec_date(pick("ValidDate", "valid_date", None))
        data["Montantdevise"] = pick("Montantdevise", "montant_devise", default="")
        data["Idevise"] = str(pick("Idevise", "i_devise", default="EUR"))
        if not data["CompteNum"]:
            raise FECError(f"Ligne FEC #{fallback_number} sans CompteNum.")
        return self._finalize(data)

    def _rows_from_raw_transaction(self, t: dict, fallback_number: int) -> List[List[str]]:
        """Transaction bancaire brute -> écriture double (banque / contrepartie).

        amount > 0 : encaissement  -> 512xxx débit / contrepartie crédit
        amount < 0 : décaissement  -> contrepartie débit / 512xxx crédit
        """
        raw_amount = t.get("amount", t.get("montant", "0"))
        try:
            amount = Decimal(str(raw_amount).replace(",", ".")).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
        except InvalidOperation as exc:
            raise FECError(f"Montant de transaction invalide: {raw_amount!r}") from exc

        if amount == ZERO:
            logger.debug("Transaction #%s à zéro ignorée dans le FEC.", fallback_number)
            return []

        bank_account = str(t.get("bank_account", "512000"))
        counterpart = str(t.get("category", t.get("account", "606000")))
        label = str(t.get("description", t.get("libelle", "")))[:254]
        fec_date = _fec_date(t.get("date"))
        jcode = str(t.get("journal_code", "BQ"))

        common = {
            "JournalCode": jcode,
            "JournalLib": JOURNAL_LABELS.get(jcode, f"Journal {jcode}"),
            "EcritureNum": str(t.get("ecriture_num", fallback_number)),
            "EcritureDate": fec_date,
            "PieceRef": str(t.get("piece_ref", "")),
            "PieceDate": fec_date,
            "EcritureLib": label,
            "ValidDate": fec_date,
            "Idevise": "EUR",
        }
        abs_amount = abs(amount)
        if amount > ZERO:  # encaissement
            debit_line = {"CompteNum": bank_account, "CompteLib": "Banque", "Debit": abs_amount, "Credit": ZERO}
            credit_line = {"CompteNum": counterpart, "CompteLib": label, "Debit": ZERO, "Credit": abs_amount}
        else:              # décaissement
            debit_line = {"CompteNum": counterpart, "CompteLib": label, "Debit": abs_amount, "Credit": ZERO}
            credit_line = {"CompteNum": bank_account, "CompteLib": "Banque", "Debit": ZERO, "Credit": abs_amount}

        rows = []
        for line in (debit_line, credit_line):
            data = self._base_row()
            data.update(common)
            data.update(line)
            rows.append(self._finalize(data))
        return rows


# ---------------------------------------------------------------------------
# Fonctions pratiques module-level
# ---------------------------------------------------------------------------

_default_generator: FECGenerator | None = None


def get_fec_generator(company_name: str = "Entreprise") -> FECGenerator:
    """Retourne le générateur FEC singleton."""
    global _default_generator
    if _default_generator is None:
        _default_generator = FECGenerator(company_name=company_name)
    return _default_generator


def generate_fec(transactions: list, company_name: str = "Entreprise") -> bytes:
    """Raccourci module : génère le FEC à partir de n'importe quelle source."""
    return get_fec_generator(company_name).generate_fec(list(transactions))


def build_filename(company_siren: str = "", fiscal_year: int | None = None) -> str:
    """Nom de fichier FEC recommandé par la DGFiP :
    <SIREN>_FEC_<exercice>.txt (repli 'export' si SIREN inconnu).
    """
    year = fiscal_year or datetime.now().year
    siren = (company_siren or "export").strip().replace(" ", "")
    return f"{siren}_FEC_{year}.txt"
