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
# Branding « page patron » : en-tête/pied répétés sur CHAQUE page du PDF
# ---------------------------------------------------------------------------
# ⚠️ CONTRAINTE CHROMIUM : headerTemplate/footerTemplate n'acceptent NI classes
# CSS ni feuille de style externe — uniquement des styles INLINE sur les
# éléments. Les spans <span class="pageNumber">/<span class="totalPages"> sont
# les seuls sélecteurs reconnus par Chromium (remplacés à l'impression), d'où
# leur classe obligatoire ici ; tout le reste est stylé en `style=""` inline.
# LIMITATION CONNUE : Chromium peut ne pas rendre une image data-URI dans le
# headerTemplate selon les versions/builds — la dégradation acceptée est alors
# un en-tête texte répété, le logo restant visible sur la page 1 via le bloc
# brandé injecté dans le corps des templates Jinja (company.logo_data_uri).
# ---------------------------------------------------------------------------

_BRAND_FONT = ("font-family:'Inter',-apple-system,BlinkMacSystemFont,"
               "'Segoe UI',system-ui,sans-serif;")


def _esc(value: object) -> str:
    """Échappement minimal pour injection sûre dans un fragment HTML inline."""
    from markupsafe import escape
    return str(escape("" if value is None else str(value)))


def build_brand(company: Optional[dict]) -> Optional[dict]:
    """
    Construit le dict de branding « page patron » depuis les infos société :
        {
          "header_chromium": str,  # HTML à styles INLINE (headerTemplate)
          "footer_chromium": str,  # HTML à styles INLINE (footerTemplate)
          "css_weasyprint":  str,  # bloc <style> @page margin-boxes
        }
    Retourne None si aucune info société significative (comportement actuel).
    """
    c = {**DEFAULT_COMPANY, **(company or {})}
    if not any(str(c.get(k, "")).strip() for k in ("name", "logo_data_uri", "rcs", "siret")):
        return None

    name = _esc(c.get("name") or "Société")
    legal_form = _esc(c.get("legal_form") or "")
    capital = _esc(c.get("capital") or "—")
    address = _esc(c.get("address") or "")
    city = _esc(c.get("city") or "")
    rcs = _esc(c.get("rcs") or "—")
    siret = _esc(c.get("siret") or "—")
    logo = str(c.get("logo_data_uri") or "").strip()
    # Data URI valide uniquement (on n'injecte jamais une URL externe).
    logo_ok = logo.startswith("data:image/") and len(logo) <= 1_500_000

    coords = " · ".join(x for x in (legal_form, f"capital {capital} €" if capital != "—" else "",
                                    address, city) if x)
    img_html = (f"<img src=\"{logo}\" style=\"height:36px;width:auto;"
                f"margin-right:10px;vertical-align:middle;background:#ffffff;"
                f"padding:4px;border-radius:4px;\" />"
                if logo_ok else "")
    header_chromium = (
        "<div style=\"" + _BRAND_FONT +
        "display:flex;align-items:center;justify-content:space-between;"
        "width:100%;padding:0 15mm;font-size:8pt;color:#1e3a8a;"
        "border-bottom:1px solid #c7d2fe;\">"
        f"<div style=\"display:flex;align-items:center;\">{img_html}"
        f"<div><div style=\"font-weight:700;font-size:10pt;\">{name}</div>"
        f"<div style=\"font-size:7.5pt;color:#555;\">{coords}</div></div></div>"
        f"<div style=\"font-size:7.5pt;color:#555;\">Document INPI — dépôt légal</div>"
        "</div>"
    )
    footer_chromium = (
        # Pied de page DISCRET — spec cabinet : fine bordure supérieure grise,
        # texte gris 8pt, société à gauche / pagination à droite.
        # ⚠️ Chromium/Playwright impose un body margin:8px par défaut dans le
        # footerTemplate ; sans reset inline, la bordure et les pages sont
        # rognées sur ~8px → débordements/pagination cassée. D'où margin:0.
        "<body style=\"margin:0;padding:0;\">"
        "<div style=\"" + _BRAND_FONT +
        "width:100%;box-sizing:border-box;"
        "padding:10px 30px;font-size:8pt;color:#6b7280;"
        "border-top:1px solid #e5e7eb;"
        "display:flex;justify-content:space-between;align-items:center;\">"
        f"<div>{name} — {legal_form}</div>"
        "<div>Page <span class=\"pageNumber\"></span> / "
        "<span class=\"totalPages\"></span></div>"
        "</div></body>"
    )

    # --- WeasyPrint : @page margin boxes (@top-center / @bottom-center) ---
    # En content:, url(data-URI) est mal supporté par WeasyPrint dans les
    # margin boxes -> repli DOCUMENTAIRE : nom + coordonnées en texte (le logo
    # reste visible sur la page 1, injecté dans le corps par les templates).
    top_text = f"{name} — {coords}" if coords else name
    # content: chaînes + counters concaténés (syntaxe CSS : "…" counter(page) …).
    css_weasyprint = (
        "@page {\n"
        "  size: A4 portrait;\n"
        "  margin-top: 25mm;\n"
        "  margin-bottom: 20mm;\n"
        "  @top-center {\n"
        f"    content: \"{top_text}\";\n"
        "    font-family: 'Inter', 'Segoe UI', Arial, sans-serif;\n"
        "    font-size: 8.5pt; color: #1e3a8a; font-weight: 600;\n"
        "    border-bottom: 1px solid #c7d2fe; width: 100%; padding-bottom: 2mm;\n"
        "    vertical-align: bottom;\n"
        "  }\n"
        "  @bottom-center {\n"
        f"    content: \"{name} — {legal_form} — Page \" counter(page) \" / \" counter(pages);\n"
        "    font-family: 'Inter', 'Segoe UI', Arial, sans-serif;\n"
        "    font-size: 8pt; color: #6b7280;\n"
        "    border-top: 1px solid #e5e7eb; width: 100%; padding-top: 1.5mm;\n"
        "    vertical-align: top;\n"
        "  }\n"
        "}\n"
    )
    return {
        "header_chromium": header_chromium,
        "footer_chromium": footer_chromium,
        "css_weasyprint": css_weasyprint,
    }


# ---------------------------------------------------------------------------
# Export PDF (double moteur : WeasyPrint preferred, Chromium/Playwright fallback)
# ---------------------------------------------------------------------------
def html_to_pdf(html: str, brand: Optional[dict] = None) -> bytes:
    """
    Convertit un document HTML A4 en PDF — double moteur.

    brand : dict build_brand() optionnel — en-tête/pied « page patron » répétés
    sur chaque page (headerTemplate/footerTemplate Chromium, @page margin boxes
    WeasyPrint). brand=None => comportement STRICTEMENT inchangé (marges
    historiques 12mm, aucun template d'en-tête/pied, aucun CSS injecté).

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
    if brand is None:
        # --- Comportement actuel STRICTEMENT inchangé (régression tests) ---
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

    # --- Branding « page patron » : en-tête/pied répétés sur chaque page ---
    # WeasyPrint : injection du bloc @page (margin boxes) dans <head>.
    try:
        from weasyprint import HTML              # type: ignore
        branded_html = _inject_weasy_css(html, brand.get("css_weasyprint", ""))
        pdf_bytes = HTML(string=branded_html).write_pdf()
        logger.info("PDF brandé généré via WeasyPrint (%d octets)", len(pdf_bytes))
        return pdf_bytes
    except (OSError, ImportError, RuntimeError) as exc:
        logger.warning("WeasyPrint indisponible (%s) — repli Chromium brandé", exc)

    # Chromium/Playwright : headerTemplate/footerTemplate (styles INLINE
    # obligatoires) + marges PREMIUM calées sur la charte « cabinet » :
    #   top 25mm    -> espace pour l'en-tête brandé répété (et bandeau
    #                 dégradé de page 1 tiré au bord via negative margins),
    #   bottom 20mm -> pied de page discret,
    #   left/right 15mm -> respiration latérale aérée.
    # Sans ces marges, Chromium ROGNNE l'en-tête et le pied de page.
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
                    header_template=brand.get("header_chromium", ""),
                    footer_template=brand.get("footer_chromium", ""),
                    display_header_footer=bool(
                        brand.get("header_chromium") or brand.get("footer_chromium")),
                    margin={
                        "top": "25mm",     # espace pour l'en-tête premium
                        "bottom": "20mm",  # espace pour le pied de page
                        "left": "15mm",
                        "right": "15mm",
                    },
                )
            finally:
                browser.close()
        if pdf:
            logger.info("PDF brandé généré via Chromium/Playwright (%d octets)", len(pdf))
            return pdf
    except Exception as exc:
        logger.error("Échec Playwright/Chromium (brand) : %s", exc)
    raise RuntimeError("Aucun moteur PDF disponible (ni weasyprint ni chromium)")


def _inject_weasy_css(html: str, css: str) -> str:
    """Injecte un bloc <style> CSS dans le <head> d'un document HTML complet.

    Repli si pas de </head> : juste après <html…>, puis en préfixe absolu.
    """
    if not css:
        return html
    block = f"<style>{css}</style>"
    lowered = html.lower()
    idx = lowered.find("</head>")
    if idx != -1:
        return html[:idx] + block + html[idx:]
    idx = lowered.find("<html")
    if idx != -1:
        close = lowered.find(">", idx)
        if close != -1:
            return html[:close + 1] + block + html[close + 1:]
    return block + html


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
