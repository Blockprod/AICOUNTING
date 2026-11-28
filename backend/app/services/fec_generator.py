"""
AICOUNTING - Générateur FEC conforme DGFiP (BOI-CF-OTH-20-40-30 / article L.13 G LPF)
17 colonnes obligatoires, séparateur TAB, UTF-8 avec BOM, dates JJMMAAAA.
"""
from __future__ import annotations

import logging
from decimal import Decimal

from app.services.accounting_engine import AccountingEngine, JournalEntry, account_label

logger = logging.getLogger("aiccounting.fec")

FEC_COLUMNS: list[str] = [
    "JournalCode",
    "JournalLib",
    "EcritureNum",
    "EcritureDate",
    "PieceJustificative",
    "Lettre",
    "CompteNum",
    "CompteLib",
    "Tiers",
    "MontantDebit",
    "MontantCredit",
    "SensMouvement",
    "MontantTVA",
    "CodeTVA",
    "BaseObligationsDeclarees",
    "DateCheque",
    "NumCheque",
]

TVA_CODE_BY_RATE: dict[str, str] = {
    "20.0": "G",
    "10.0": "B",
    "5.5": "C",
    "2.1": "D",
    "0.0": "P",
}


def _fr_date_to_fec(date_str: str) -> str:
    """Convertit YYYY-MM-DD / DD/MM/YYYY -> JJMMAAAA."""
    s = str(date_str or "").strip()
    if not s:
        return ""
    if "-" in s:
        parts = s.split("-")
        if len(parts[0]) == 4:
            return f"{parts[2]}{parts[1]}{parts[0]}"
        if len(parts[-1]) == 4:
            return f"{parts[0].zfill(2)}{parts[1].zfill(2)}{parts[2]}"
    if "/" in s:
        parts = s.split("/")
        if len(parts[-1]) == 4:
            return f"{parts[0].zfill(2)}{parts[1].zfill(2)}{parts[2]}"
        if len(parts[0]) == 4:
            return f"{parts[2]}{parts[1]}{parts[0]}"
    if len(s) == 8 and s.isdigit():
        return s
    logger.warning("Date non reconnue pour le FEC : %r", date_str)
    return s


def _amount(value) -> str:
    """Montant FEC : format décimal avec point, jamais négatif isolé."""
    d = Decimal(str(value or "0")).quantize(Decimal("0.01"))
    return f"{d:.2f}"


class FECGenerator:
    """Générateur FEC conforme DGFiP à partir d'un AccountingEngine."""

    def __init__(
        self,
        journal_code: str = "AC",
        journal_lib: str = "Achats",
        default_tiers: str = "",
    ) -> None:
        self.journal_code = journal_code
        self.journal_lib = journal_lib
        self.default_tiers = default_tiers

    def _tva_info(self, entry: JournalEntry) -> tuple[str, str]:
        """Extrait (montant_tva, code_tva) de l'écriture si une ligne TVA existe."""
        for line in entry.lines:
            if line.compte.startswith("4457") or line.compte.startswith("4456"):
                rate_key = None
                lib = line.libelle or ""
                for rate in ("20.0", "10.0", "5.5", "2.1"):
                    if f"{rate}%" in lib or f"{rate.replace('.0', '')}%" in lib:
                        rate_key = rate
                        break
                code = TVA_CODE_BY_RATE.get(rate_key or "20.0", "")
                return _amount(line.montant), code
        return "0.00", ""

    def generate_rows(self, engine: AccountingEngine) -> list[list[str]]:
        """Retourne les lignes du FEC (sans en-tête), une par ligne d'écriture."""
        rows: list[list[str]] = []
        for entry in engine.entries:
            tva_amount, tva_code = self._tva_info(entry)
            for line in entry.lines:
                row = [
                    self.journal_code,
                    self.journal_lib,
                    str(entry.numero),
                    _fr_date_to_fec(entry.date),
                    entry.piece or "PCG",
                    "",
                    line.compte,
                    account_label(line.compte) or line.libelle[:50],
                    self.default_tiers or line.libelle[:50],
                    _amount(line.montant) if line.sens == "D" else "0.00",
                    _amount(line.montant) if line.sens == "C" else "0.00",
                    line.sens,
                    tva_amount,
                    tva_code,
                    "",
                    "",
                    "",
                ]
                assert len(row) == 17, f"Ligne FEC invalide : {len(row)} colonnes au lieu de 17"
                rows.append(row)
        return rows

    def generate(self, engine: AccountingEngine) -> str:
        """Contenu FEC complet : en-tête + lignes, séparateur TAB, CRLF."""
        lines = ["\t".join(FEC_COLUMNS)]
        lines += ["\t".join(row) for row in self.generate_rows(engine)]
        return "\r\n".join(lines) + "\r\n"

    def generate_bytes(self, engine: AccountingEngine) -> bytes:
        """Export binaire UTF-8 avec BOM."""
        return self.generate(engine).encode("utf-8-sig")

    @staticmethod
    def validate(fec_text: str) -> dict:
        """Auto-contrôle qualité du FEC (structure + équilibre)."""
        errors: list[str] = []
        # ⚠️ CRITIQUE : NE PAS utiliser .strip() car il rogne les tabulations finales
        # Utiliser splitlines() directement qui gère \r\n, \n, \r
        lines = [ln for ln in fec_text.splitlines() if ln != ""]
        if not lines:
            return {
                "ok": False,
                "erreurs": ["FEC vide"],
                "nb_lignes": 0,
                "total_debit": "0.00",
                "total_credit": "0.00",
            }
        header = lines[0].split("\t")
        if header != FEC_COLUMNS:
            errors.append(
                f"En-têtes invalides : attendu {len(FEC_COLUMNS)} colonnes exactes DGFiP"
            )
        total_d = total_c = Decimal("0.00")
        n = 0
        for i, raw in enumerate(lines[1:], start=2):
            cols = raw.split("\t")
            if len(cols) != len(FEC_COLUMNS):
                errors.append(
                    f"Ligne {i} : {len(cols)} colonnes au lieu de {len(FEC_COLUMNS)}"
                )
                continue
            try:
                total_d += Decimal(cols[9])
                total_c += Decimal(cols[10])
            except Exception:
                errors.append(f"Ligne {i} : montants non numériques")
                continue
            if not cols[3] or len(cols[3]) != 8:
                errors.append(f"Ligne {i} : EcritureDate invalide (attendu JJMMAAAA)")
            if not cols[4]:
                errors.append(f"Ligne {i} : PieceJustificative vide")
            n += 1
        if total_d != total_c:
            errors.append(f"FEC déséquilibré : ΣDébits={total_d} != ΣCrédits={total_c}")
        return {
            "ok": not errors,
            "erreurs": errors[:20],
            "nb_lignes": n,
            "total_debit": f"{total_d:.2f}",
            "total_credit": f"{total_c:.2f}",
        }
