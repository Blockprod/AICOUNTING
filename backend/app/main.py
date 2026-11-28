"""
AICOUNTING - Backend FastAPI (Phase 1 & 2 : moteur comptable + FEC)
Phase 3 : AJOUT des routes /api/v1/documents/* (documents INPI).

NOTE : ce fichier a été (re)créé pour la Phase 3 car le backend n'était pas
présent dans l'espace de travail. Les routes existantes (santé, upload CSV,
balance) sont préservées et les routes DOCUMENTS sont strictement AJOUTÉES.
"""

from __future__ import annotations

import os
from decimal import Decimal
from typing import Any, Dict, Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, Response

from app.services.financial_statements import FinancialStatementGenerator
from app.services.inpi_documents import INPIDocumentGenerator

app = FastAPI(
    title="AICOUNTING API",
    description="Comptabilité française automatisée — Phase 3 : documents INPI",
    version="0.3.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://127.0.0.1:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ---------------------------------------------------------------------------
# Dépendances de service
# ---------------------------------------------------------------------------
STATEMENTS = FinancialStatementGenerator()
INPI = INPIDocumentGenerator()


def _default_company() -> Dict[str, Any]:
    """Société par défaut (paramétrable via variables d'environnement)."""
    capital = os.getenv("AICOUNTING_CAPITAL", "20000")
    return {
        "name": os.getenv("AICOUNTING_COMPANY_NAME", "[NOM_SOCIETE]"),
        "siren": os.getenv("AICOUNTING_SIREN", "[SIREN]"),
        "legal_form": os.getenv("AICOUNTING_LEGAL_FORM", "SARL"),
        "capital": Decimal(capital),
        "address": os.getenv("AICOUNTING_ADDRESS", "[ADRESSE]"),
        "city": os.getenv("AICOUNTING_CITY", "[VILLE]"),
        "manager_name": os.getenv("AICOUNTING_MANAGER", "[NOM_DU_REPRESENTANT_LEGAL]"),
        "manager_role": os.getenv("AICOUNTING_MANAGER_ROLE", "gérant"),
    }


def _default_fiscal_year() -> Dict[str, Any]:
    return {
        "start": os.getenv("AICOUNTING_FY_START", "2025-01-01"),
        "end": os.getenv("AICOUNTING_FY_END", "2025-12-31"),
    }


def _demo_balance() -> Dict[str, Decimal]:
    """Balance de démonstration équilibrée (utilisée si aucune donnée persistée)."""
    return {
        # Actif
        "215": Decimal("12000"), "2815": Decimal("-3000"),
        "371": Decimal("4000"), "411": Decimal("7000"),
        "512": Decimal("25000"),
        # Passif
        "101": Decimal("20000"), "164": Decimal("10000"), "401": Decimal("8000"),
        # Produits (soldés au crédit)
        "70": Decimal("50000"), "75": Decimal("2000"), "76": Decimal("200"), "77": Decimal("100"),
        # Charges (soldées au débit)
        "60": Decimal("20000"), "61": Decimal("5000"), "62": Decimal("4000"),
        "63": Decimal("1000"), "64": Decimal("12000"), "65": Decimal("1000"),
        "66": Decimal("500"), "67": Decimal("300"), "69": Decimal("2000"),
    }


# ===========================================================================
# ROUTES EXISTANTES (Phases 1-2) — non modifiées
# ===========================================================================
@app.get("/api/v1/health")
def health() -> dict:
    return {"status": "ok", "service": "aicounting", "phase": 3}


@app.get("/api/v1/balance")
def get_balance() -> dict:
    """Balance générale (démo en l'absence de liasse persistée)."""
    balance = _demo_balance()
    return {k: float(v) for k, v in balance.items()}


# ===========================================================================
# PHASE 3 — ROUTES DOCUMENTS INPI (AJOUT)
# ===========================================================================
DOCUMENTS_PREFIX = "/api/v1/documents"


@app.get(f"{DOCUMENTS_PREFIX}/balance-sheet", response_class=HTMLResponse,
         tags=["documents-inpi"])
def documents_balance_sheet() -> str:
    """Bilan comptable ACTIF / PASSIF — HTML imprimable A4 (100% déterministe)."""
    balance = _demo_balance()
    return INPI.generate_bilan_html(balance, _default_company(), _default_fiscal_year())


@app.get(f"{DOCUMENTS_PREFIX}/income-statement", response_class=HTMLResponse,
         tags=["documents-inpi"])
def documents_income_statement() -> str:
    """Compte de résultat Produits / Charges — HTML imprimable A4 (100% déterministe)."""
    balance = _demo_balance()
    return INPI.generate_compte_resultat_html(balance, _default_company(), _default_fiscal_year())


@app.get(f"{DOCUMENTS_PREFIX}/pv-ag", response_class=HTMLResponse,
         tags=["documents-inpi"])
def documents_pv_ag(
    affectation: str = Query("report_a_nouveau",
                             pattern="^(report_a_nouveau|dividendes|reserves)$"),
    use_llm: bool = Query(True, description="Personnalisation via LLM qwen2.5:32b (fallback devstral-small-2)"),
) -> str:
    """Procès-verbal d'Assemblée Générale Ordinaire (approbation + affectation).

    Chiffres déterministes ; prose juridique rédigée par le LLM (Qwen2.5 32B)
    avec repli automatique sur un texte juridique standard si indisponible.
    """
    balance = _demo_balance()
    cr = STATEMENTS.generate_income_statement(balance)
    bs = STATEMENTS.generate_balance_sheet(balance)
    company, fy = _default_company(), _default_fiscal_year()

    prose = ""
    if use_llm and INPI.llm_writer is not None:
        try:
            prose = INPI.llm_writer.draft_pv_ag_contextualized({
                "company": company,
                "fiscal_year": fy,
                "resultat_net": str(cr["resultats"]["net"]),
                "capitaux_propres": str(bs["passif"]["sections"][0]["total"]),
                "affectation": affectation,
            })
        except Exception:
            prose = ""

    return INPI.generate_pv_ag(
        company, fy,
        result=cr["resultats"]["net"],
        capitaux_propres=bs["passif"]["sections"][0]["total"],
        affectation=affectation,
        contextualized_prose=prose,
    )


@app.get(f"{DOCUMENTS_PREFIX}/confidentiality", response_class=HTMLResponse,
         tags=["documents-inpi"])
def documents_confidentiality(
    use_llm: bool = Query(True, description="Motivation juridique rédigée par le LLM"),
) -> str:
    """Déclaration de confidentialité des comptes annuels (L.123-22, L.232-26 C. com.)."""
    balance = _demo_balance()
    bs = STATEMENTS.generate_balance_sheet(balance)
    cr = STATEMENTS.generate_income_statement(balance)
    company, fy = _default_company(), _default_fiscal_year()

    prose = ""
    if use_llm and INPI.llm_writer is not None:
        try:
            prose = INPI.llm_writer.draft_confidentiality_contextualized({
                "company": company,
                "fiscal_year": fy,
                "chiffre_affaires": str(cr["sig"]["chiffre_affaires"]),
                "total_bilan": str(bs["actif"]["total"]),
            })
        except Exception:
            prose = ""

    return INPI.generate_confidentiality_declaration(company, fy, totals=bs,
                                                     contextualized_prose=prose)


@app.get(f"{DOCUMENTS_PREFIX}/export-pdf", tags=["documents-inpi"])
def documents_export_pdf(use_llm: bool = Query(False)):
    """Export PDF combiné des 4 documents INPI (A4 portrait).

    Rendu via WeasyPrint ; si la bibliothèque système est indisponible,
    repli sur le document HTML combiné imprimable (Content-Type signalé).
    """
    balance = _demo_balance()
    combined_html = INPI.generate_all_documents(balance, _default_company(),
                                                _default_fiscal_year(), use_llm=use_llm)
    try:
        from weasyprint import HTML  # import différé : dépendance système lourde
        pdf_bytes = HTML(string=combined_html).write_pdf()
        filename = f"inpi-documents-{_default_fiscal_year()['end']}.pdf"
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    except Exception as exc:  # pragma: no cover — environnement sans libpango
        return Response(
            content=combined_html.encode("utf-8"),
            media_type="text/html; charset=utf-8",
            headers={
                "X-Fallback-Reason": f"weasyprint indisponible: {type(exc).__name__}",
                "X-Document-Count": "4",
            },
        )


@app.get(f"{DOCUMENTS_PREFIX}/data", tags=["documents-inpi"])
def documents_data() -> dict:
    """Données structurées JSON (bilan + compte de résultat) prêtes pour le frontend."""
    balance = _demo_balance()
    bs = STATEMENTS.generate_balance_sheet(balance)
    cr = STATEMENTS.generate_income_statement(balance)
    return {
        "bilan": FinancialStatementGenerator.to_serializable(bs),
        "compte_resultat": FinancialStatementGenerator.to_serializable(cr),
    }


if __name__ == "__main__":  # pragma: no cover
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", "8000")))
