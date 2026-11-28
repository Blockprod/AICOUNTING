"""
AICOUNTING - Phase 3
Génération des documents INPI via templates Jinja2 :
1. Bilan comptable (ACTIF / PASSIF)
2. Compte de résultat (Produits / Charges)
3. Procès-verbal d'Assemblée Générale Ordinaire (approbation + affectation)
4. Déclaration de confidentialité des comptes annuels

Les chiffres proviennent du moteur DÉTERMINISTE ``financial_statements`` ;
la prose juridique du PV et de la déclaration peut être enrichie par le LLM
(``LLMDocumentWriter``), avec repli 100% déterministe si indisponible.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, Optional

from jinja2 import Environment, FileSystemLoader, select_autoescape

from app.services.financial_statements import FinancialStatementGenerator, _q

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"


def _fr_amount(value: Any) -> str:
    """Format monétaire français : 1 234,56 €."""
    if value is None or value == "":
        return ""
    q = _q(Decimal(str(value)))
    s = f"{q:,.2f}".replace(",", " ").replace(".", ",")
    # espace insécable fine pour l'impression
    return s.replace(" ", "\u202f") + " €"


def _fr_date(value: Any) -> str:
    if isinstance(value, (date,)):
        return value.strftime("%d/%m/%Y")
    try:
        y, m, d = str(value).split("-")
        return f"{d}/{m}/{y}"
    except Exception:
        return str(value or "")


class INPIDocumentGenerator:
    """Producteur des 4 documents INPI au format HTML imprimable (A4)."""

    def __init__(self, templates_dir: Optional[Path] = None, llm_writer: Optional[Any] = None):
        self.env = Environment(
            loader=FileSystemLoader(str(templates_dir or TEMPLATES_DIR)),
            autoescape=select_autoescape(["html", "xml"]),
            trim_blocks=True,
            lstrip_blocks=True,
        )
        self.env.filters["amount"] = _fr_amount
        self.env.filters["frdate"] = _fr_date
        self.statements = FinancialStatementGenerator()
        self._llm_writer = llm_writer

    # ------------------------------------------------------------------ #
    @property
    def llm_writer(self):
        """Accès paresseux au rédacteur LLM (peut rester None hors service)."""
        if self._llm_writer is None:
            try:
                from app.services.llm_document_writer import LLMDocumentWriter
                self._llm_writer = LLMDocumentWriter()
            except Exception:
                self._llm_writer = False
        return self._llm_writer or None

    def _render(self, template_name: str, context: Dict[str, Any]) -> str:
        return self.env.get_template(template_name).render(**context)

    # ------------------------------------------------------------------ #
    # 1. BILAN                                                            #
    # ------------------------------------------------------------------ #
    def generate_bilan_html(self, balance: dict, company: Optional[dict] = None,
                            fiscal_year: Optional[dict] = None) -> str:
        bilan = self.generate_balance_sheet(balance)
        return self._render("bilan.html", {
            "company": company or {},
            "fiscal_year": fiscal_year or {},
            "bilan": bilan,
            "today": date.today(),
        })

    # ------------------------------------------------------------------ #
    # 2. COMPTE DE RÉSULTAT                                               #
    # ------------------------------------------------------------------ #
    def generate_compte_resultat_html(self, balance: dict, company: Optional[dict] = None,
                                      fiscal_year: Optional[dict] = None) -> str:
        cr = self.generate_income_statement(balance)
        return self._render("compte_resultat.html", {
            "company": company or {},
            "fiscal_year": fiscal_year or {},
            "cpr": cr,
            "today": date.today(),
        })

    # ------------------------------------------------------------------ #
    # 3. PROCÈS-VERBAL D'ASSEMBLÉE GÉNÉRALE                               #
    # ------------------------------------------------------------------ #
    def generate_pv_ag(self, company: dict, fiscal_year: dict, result: Decimal,
                       capitaux_propres: Optional[Decimal] = None,
                       affectation: str = "report_a_nouveau",
                       contextualized_prose: Optional[str] = None) -> str:
        """Génère le PV d'AGO (HTML A4).

        - ``result`` : résultat net de l'exercice (déterministe).
        - ``affectation`` : report_a_nouveau | dividendes | reserves | mixte
        - ``contextualized_prose`` : prose juridique optionnelle produite par le LLM.
        """
        result = _q(Decimal(str(result)))
        capitaux_propres = _q(Decimal(str(capitaux_propres))) if capitaux_propres is not None else None

        # Affectation déterministe du résultat (règles PCG / Code de commerce)
        affectations = []
        if result > 0:
            if affectation == "dividendes":
                distribuable = result
                affectations.append({"label": "Distribution de dividendes", "amount": distribuable})
            elif affectation == "reserves":
                dotation = _q(result * Decimal("0.5"))
                rdn = _q(result - dotation)
                if dotation:
                    affectations.append({"label": "Dotation à la réserve légale", "amount": dotation})
                if rdn:
                    affectations.append({"label": "Report à nouveau", "amount": rdn})
            else:  # report_a_nouveau / mixte
                affectations.append({"label": "Report à nouveau", "amount": result})
        else:
            affectations.append({"label": "Imputation sur le report à nouveau antérieur",
                                 "amount": _q(-result)})

        context = {
            "company": company,
            "fiscal_year": fiscal_year,
            "resultat_net": result,
            "capitaux_propres": capitaux_propres,
            "affectations": affectations,
            "affectation_type": affectation,
            "pv_prose": contextualized_prose or "",
            "today": date.today(),
        }
        return self._render("pv_ag.html", context)

    # ------------------------------------------------------------------ #
    # 4. DÉCLARATION DE CONFIDENTIALITÉ                                   #
    # ------------------------------------------------------------------ #
    def generate_confidentiality_declaration(self, company: dict, fiscal_year: dict,
                                             totals: Optional[dict] = None,
                                             contextualized_prose: Optional[str] = None) -> str:
        """Déclaration sur l'honneur de confidentialité des comptes annuels.

        Références légales : articles L.123-22 et L.232-26 du Code de commerce.
        """
        context = {
            "company": company,
            "fiscal_year": fiscal_year,
            "totals": totals or {},
            "conf_prose": contextualized_prose or "",
            "today": date.today(),
        }
        return self._render("confidentialite.html", context)

    # ------------------------------------------------------------------ #
    # API unifiée déterministe (ré-export pour les routes)                #
    # ------------------------------------------------------------------ #
    def generate_balance_sheet(self, balance: dict) -> dict:
        return self.statements.generate_balance_sheet(balance)

    def generate_income_statement(self, balance: dict) -> dict:
        return self.statements.generate_income_statement(balance)

    # ------------------------------------------------------------------ #
    # COMBINE : les 4 documents en un seul flux HTML (pour export PDF)    #
    # ------------------------------------------------------------------ #
    def generate_all_documents(self, balance: dict, company: dict, fiscal_year: dict,
                               use_llm: bool = True) -> str:
        bilan = self.generate_balance_sheet(balance)
        cr = self.generate_income_statement(balance)
        result = cr["resultats"]["net"]
        capitaux = bilan["passif"]["sections"][0]["total"]

        pv_prose = conf_prose = ""
        if use_llm and self.llm_writer is not None:
            data = {
                "company": company,
                "fiscal_year": fiscal_year,
                "resultat_net": str(result),
                "capitaux_propres": str(capitaux),
                "chiffre_affaires": str(cr["sig"]["chiffre_affaires"]),
                "total_bilan": str(bilan["actif"]["total"]),
            }
            try:
                pv_prose = self.llm_writer.draft_pv_ag_contextualized(data)
                conf_prose = self.llm_writer.draft_confidentiality_contextualized(data)
            except Exception:
                pv_prose = conf_prose = ""

        parts = [
            self.generate_bilan_html(balance, company, fiscal_year),
            self.generate_compte_resultat_html(balance, company, fiscal_year),
            self.generate_pv_ag(company, fiscal_year, result, capitaux,
                                contextualized_prose=pv_prose),
            self.generate_confidentiality_declaration(company, fiscal_year,
                                                     totals=bilan,
                                                     contextualized_prose=conf_prose),
        ]
        # Fusion : on retire <html>/<head>/<body> des parties pour un document unique.
        import re as _re
        bodies = []
        styles = []
        for html in parts:
            m = _re.search(r"<style>(.*?)</style>", html, _re.S)
            if m:
                styles.append(m.group(1))
            b = _re.search(r"<body[^>]*>(.*)</body>", html, _re.S)
            bodies.append(b.group(1) if b else html)
        merged_style = "\n".join(styles)
        return (
            "<!DOCTYPE html><html lang='fr'><head><meta charset='utf-8'>"
            f"<title>Documents INPI - {company.get('name', 'Société')}</title>"
            f"<style>{merged_style}\n.page-break {{ page-break-after: always; }}</style>"
            "</head><body>"
            + "<div class='page-break'></div>".join(bodies)
            + "</body></html>"
        )
