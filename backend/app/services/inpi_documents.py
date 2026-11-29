"""
AICOUNTING - Génération des documents INPI (dépôt légal des comptes annuels)
===========================================================================
Rendu HTML via Jinja2 des 4 documents du dossier de dépôt :
    - Bilan                     -> bilan.html
    - Compte de résultat        -> compte_resultat.html
    - Procès-verbal d'AG        -> pv_ag.html   (+ résolutions rédigées par LLM)
    - Mention de confidentialité-> confidentialite.html (+ texte LLM)

Et export PDF via WeasyPrint (format A4, CSS @media print des templates).

Les textes LLM (PV AG / confidentialité) sont OPTIONNELS : si Ollama est
indisponible, des fallbacks juridiques standards sont injectés — la génération
HTML/PDF ne dépend jamais du LLM.
"""

from __future__ import annotations

import io
import logging
import os
from datetime import datetime
from pathlib import Path
from typing import Optional

from jinja2 import Environment, FileSystemLoader, select_autoescape

logger = logging.getLogger("aiccounting.inpi")

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"

# Environnement Jinja2 mutualisé
_env: Optional[Environment] = None


def get_jinja_env() -> Environment:
    global _env
    if _env is None:
        _env = Environment(
            loader=FileSystemLoader(str(TEMPLATES_DIR)),
            autoescape=select_autoescape(["html", "xml"]),
            trim_blocks=True,
            lstrip_blocks=True,
        )
        _env.filters["eur"] = lambda v: f"{v} €"
    return _env


DEFAULT_COMPANY = {
    "name": os.getenv("COMPANY_NAME", "MA SOCIETE"),
    "legal_form": os.getenv("COMPANY_LEGAL_FORM", "SAS"),
    "capital": os.getenv("COMPANY_CAPITAL", "1 000.00"),
    "address": os.getenv("COMPANY_ADDRESS", "1 rue de l'Exemple, 75001 Paris"),
    "city": os.getenv("COMPANY_CITY", "Paris"),
    "rcs": os.getenv("COMPANY_RCS", "—"),
    "siret": os.getenv("COMPANY_SIRET", "—"),
    "vat_number": os.getenv("COMPANY_VAT", "—"),
    "manager": os.getenv("COMPANY_MANAGER", "Le Président"),
}

DEFAULT_FISCAL_YEAR = {
    "label": os.getenv("FISCAL_YEAR_LABEL", "Exercice 2025-2026"),
    "start_date": os.getenv("FISCAL_YEAR_START", "2025-01-01"),
    "end_date": os.getenv("FISCAL_YEAR_END", "2025-12-31"),
}


def _base_context(company: dict, fiscal_year: dict) -> dict:
    return {
        "company": {**DEFAULT_COMPANY, **(company or {})},
        "fiscal_year": {**DEFAULT_FISCAL_YEAR, **(fiscal_year or {})},
        "generated_at": datetime.now().strftime("%d/%m/%Y à %H:%M"),
    }


# ---------------------------------------------------------------------------
# Documents HTML
# ---------------------------------------------------------------------------
def render_bilan(bilan: dict, company: Optional[dict] = None,
                 fiscal_year: Optional[dict] = None) -> str:
    """Bilan ACTIF/PASSIF au format HTML imprimable."""
    ctx = _base_context(company or {}, fiscal_year or {})
    ctx["bilan"] = bilan
    html = get_jinja_env().get_template("bilan.html").render(**ctx)
    logger.info("Document 'bilan.html' rendu (%d octets)", len(html))
    return html


def render_compte_resultat(cr: dict, company: Optional[dict] = None,
                           fiscal_year: Optional[dict] = None) -> str:
    """Compte de résultat + SIG au format HTML imprimable."""
    ctx = _base_context(company or {}, fiscal_year or {})
    ctx["cr"] = cr
    html = get_jinja_env().get_template("compte_resultat.html").render(**ctx)
    logger.info("Document 'compte_resultat.html' rendu (%d octets)", len(html))
    return html


def render_pv_ag(bilan: dict, cr: dict, company: Optional[dict] = None,
                 fiscal_year: Optional[dict] = None,
                 llm_resolutions: Optional[dict] = None) -> str:
    """
    PV d'AG ordinaire annuelle.
    llm_resolutions : {1: html, 2: html, 3: html, 4: html} issus de
    LLMDocumentWriter.write_pv_ag() — sinon le template utilise ses propres
    textes standards.
    """
    ctx = _base_context(company or {}, fiscal_year or {})
    ctx["bilan"] = bilan
    ctx["cr"] = cr
    ctx["ag"] = {
        "year": (ctx["fiscal_year"]["end_date"] or "")[:4] or datetime.now().year,
        "date": datetime.now().strftime("%d/%m/%Y"),
        "hour": "10h00",
        "end_hour": "11h00",
        "questions_diverses": "aucune.",
    }
    resolutions = llm_resolutions or {}
    for i in range(1, 5):
        key = f"pv_html_{['premiere', 'deuxieme', 'troisieme', 'quatrieme'][i - 1]}"
        # Les textes (LLM ou fallback) sont du HTML autorisé -> marqués |safe dans le tpl
        val = resolutions.get(i) or resolutions.get(str(i))
        if val:
            from markupsafe import Markup
            ctx[key] = Markup(val)

    # Extraction des données financières (structure réelle : clés directes du dict bilan)
    resultat_net = "0.00"
    capitaux_propres = "0.00"
    if isinstance(bilan, dict):
        resultat_net = str(bilan.get("resultat_net", "0.00"))
        capitaux_propres = str(bilan.get("capitaux_propres_total", "0.00"))
    total_produits = None
    if isinstance(cr, dict):
        if resultat_net == "0.00":
            resultat_net = str(cr.get("resultat_net") or cr.get("resultat") or "0.00")
        tp = cr.get("total_produits")
        if tp is not None:
            try:
                total_produits = f"{float(tp):.2f}"
            except (ValueError, TypeError):
                total_produits = None

    def _to_float(v):
        try:
            return float(str(v).replace(" ", "").replace(",", "."))
        except (ValueError, TypeError):
            return None

    rn_val = _to_float(resultat_net) or 0.0
    cp_val = _to_float(capitaux_propres)
    # Capitaux propres : à défaut de clé directe exploitable, on estime
    # capital + réserves + résultat net (postes du passif / total_passif - dettes).
    if (cp_val is None or abs(cp_val) < 0.005) and isinstance(bilan, dict):
        guess = None
        try:
            passif = bilan.get("passif")
            if isinstance(passif, list):
                acc = 0.0
                found = False
                for p in passif:
                    if not isinstance(p, dict):
                        continue
                    poste = str(p.get("poste", "")).upper()
                    val = _to_float(p.get("montant", 0)) or 0.0
                    if "CAPITAL" in poste or "RÉSERVE" in poste or "RESERVE" in poste \
                            or "RÉSULTAT" in poste or "RESULTAT" in poste:
                        acc += val
                        found = True
                if found:
                    guess = acc
            if guess is None:
                tp_ = _to_float(bilan.get("total_passif"))
                if tp_ is not None:
                    guess = tp_ - max(rn_val, 0.0)
        except (ValueError, TypeError):
            guess = None
        if guess:
            cp_val = guess

    # Formatage strict 2 décimales avec POINT décimal (ex: 2500.00)
    resultat_net_fmt = f"{rn_val:.2f}" if rn_val is not None else "0.00"
    capitaux_propres_fmt = f"{cp_val:.2f}" if cp_val is not None else "0.00"

    ctx["resultat_net"] = resultat_net_fmt
    ctx["capitaux_propres"] = capitaux_propres_fmt
    if total_produits is not None:
        ctx["total_produits"] = total_produits
    html = get_jinja_env().get_template("pv_ag.html").render(**ctx)
    logger.info("Document 'pv_ag.html' rendu (%d octets)", len(html))
    return html


def render_confidentialite(company: Optional[dict] = None,
                           fiscal_year: Optional[dict] = None,
                           llm_html: Optional[str] = None) -> str:
    """Mention/déclaration de confidentialité (texte LLM optionnel)."""
    ctx = _base_context(company or {}, fiscal_year or {})
    if llm_html:
        from markupsafe import Markup
        ctx["confidentiality_html"] = Markup(llm_html)
    html = get_jinja_env().get_template("confidentialite.html").render(**ctx)
    logger.info("Document 'confidentialite.html' rendu (%d octets)", len(html))
    return html


# ---------------------------------------------------------------------------
# Export PDF (double moteur : WeasyPrint preferred, Chromium/Playwright fallback)
# ---------------------------------------------------------------------------
def html_to_pdf(html: str) -> bytes:
    """
    Convertit un document HTML A4 en PDF — double moteur.

    1. WeasyPrint (rendu préféré, pixel-perfect) — mais il exige les
       bibliothèques système GTK3/Pango (libgobject-2.0-0, libpango…),
       absentes par défaut sous Windows : l'import peut lever OSError,
       ImportError ou RuntimeError.
    2. Repli Chromium headless via Playwright : c'est exactement le même
       moteur de rendu que l'aperçu HTML du navigateur, donc le PDF est
       strictement identique à l'aperçu (CSS moderne, pagination propre).
       Aucun GTK requis sous Windows — installation :
           pip install -r requirements.txt
           python -m playwright install chromium

    Note : xhtml2pdf a été retiré — limité au CSS 2.1, il tronquait les
    documents conçus pour WeasyPrint/Chromium (démarrage mid-document,
    fuite de CSS brut dans le texte).

    Fréquence d'appel faible (téléchargements à la demande) : on lance et
    ferme un navigateur Chromium par rendu plutôt que de maintenir un
    process persistant — simplicité et absence de fuite de mémoire.
    html_to_pdf est appelée via anyio.to_thread : l'API sync de Playwright
    est correcte dans ce thread.

    Lève RuntimeError("Aucun moteur PDF disponible") si les deux moteurs
    sont indisponibles (cas géré en 503 par la route FastAPI).
    """
    try:
        from weasyprint import HTML          # rendu préféré (pixel-perfect)
        pdf_bytes = HTML(string=html).write_pdf()
        logger.info("PDF généré via WeasyPrint (%d octets)", len(pdf_bytes))
        return pdf_bytes
    except (OSError, ImportError, RuntimeError) as exc:
        logger.warning("WeasyPrint indisponible (%s) — repli Chromium (Playwright)", exc)
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch()
            try:
                page = browser.new_page()
                page.set_content(html, wait_until="networkidle")
                pdf = page.pdf(
                    format="A4",
                    print_background=True,
                    margin={"top": "12mm", "bottom": "12mm",
                            "left": "10mm", "right": "10mm"},
                )
            finally:
                browser.close()
        if pdf:
            logger.info("PDF généré via Chromium/Playwright (%d octets)", len(pdf))
            return pdf
    except Exception as exc:
        logger.error("Échec Playwright/Chromium : %s", exc)
    raise RuntimeError("Aucun moteur PDF disponible (ni weasyprint ni chromium)")


def generate_full_dossier(engine, company: Optional[dict] = None,
                          fiscal_year: Optional[dict] = None,
                          use_llm: bool = True) -> dict:
    """
    Produit le dossier complet de dépôt : dicts {html, pdf} pour chaque doc.
    use_llm=False force les textes standards (rapide / hors-ligne).
    """
    from app.services.financial_statements import (
        generate_balance_sheet,
        generate_income_statement,
    )

    bilan = generate_balance_sheet(engine)
    cr = generate_income_statement(engine)

    resolutions = None
    conf_text = None
    if use_llm:
        try:
            from app.services.llm_document_writer import LLMDocumentWriter
            writer = LLMDocumentWriter()
            resolutions = writer.write_pv_ag(
                company or DEFAULT_COMPANY, fiscal_year or DEFAULT_FISCAL_YEAR, bilan, cr
            ).get("resolutions")
            conf_text = writer.write_confidentiality(
                company or DEFAULT_COMPANY, fiscal_year or DEFAULT_FISCAL_YEAR
            )
        except Exception as exc:  # jamais bloquant
            logger.warning("Rédaction LLM indisponible (%s) -> textes standards", exc)

    docs = {
        "bilan": render_bilan(bilan, company, fiscal_year),
        "compte_resultat": render_compte_resultat(cr, company, fiscal_year),
        "pv_ag": render_pv_ag(bilan, cr, company, fiscal_year, resolutions),
        "confidentialite": render_confidentialite(company, fiscal_year, conf_text),
    }
    return {"data": {"bilan": bilan, "compte_resultat": cr}, "html": docs}
