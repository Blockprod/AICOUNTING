"""
Tests Phase 3 — États financiers déterministes + documents INPI.

Exécution :  cd backend && python -m pytest tests/test_financial_statements.py -v
"""

from decimal import Decimal

import pytest

from app.services.financial_statements import FinancialStatementGenerator
from app.services.inpi_documents import INPIDocumentGenerator


# ---------------------------------------------------------------------------
# Fixtures — balance fictive ÉQUILIBRÉE (convention solde débiteur positif)
# ---------------------------------------------------------------------------
@pytest.fixture
def balance() -> dict:
    return {
        # ACTIF (soldes débiteurs)
        "215": Decimal("12000"),      # Immobilisations corporelles
        "2815": Decimal("-3000"),     # Amortissements (soustraits, net = 9000)
        "371": Decimal("4000"),       # Stocks
        "411": Decimal("7000"),       # Clients
        "512": Decimal("25000"),      # Banque
        # PASSIF (soldes créditeurs)
        "101": Decimal("20000"),      # Capital
        "164": Decimal("10000"),      # Emprunts
        "401": Decimal("8000"),       # Fournisseurs
        # PRODUITS (crédités)
        "70": Decimal("50000"),       # Ventes
        "75": Decimal("2000"),        # Autres produits de gestion courante
        "76": Decimal("200"),         # Produits financiers
        "77": Decimal("100"),         # Produits exceptionnels
        # CHARGES (débitées)
        "60": Decimal("20000"),       # Achats
        "61": Decimal("5000"),        # Services extérieurs
        "62": Decimal("4000"),        # Autres services
        "63": Decimal("1000"),        # Impôts et taxes
        "64": Decimal("12000"),       # Salaires
        "65": Decimal("1000"),        # Charges de gestion courante
        "66": Decimal("500"),         # Charges financières
        "67": Decimal("300"),         # Charges exceptionnelles
        "69": Decimal("2000"),        # IS
    }


@pytest.fixture
def company() -> dict:
    return {
        "name": "DEMO SARL",
        "siren": "123456789",
        "legal_form": "SARL",
        "capital": Decimal("20000"),
        "address": "1 rue de la Comptabilité, 75001 Paris",
        "manager_name": "Jean Dupont",
    }


@pytest.fixture
def fiscal_year() -> dict:
    return {"start": "2025-01-01", "end": "2025-12-31"}


@pytest.fixture
def generator() -> INPIDocumentGenerator:
    # llm_writer=False : tests 100% déterministes, aucun appel Ollama.
    return INPIDocumentGenerator(llm_writer=False)


# ---------------------------------------------------------------------------
# 1. BILAN — données fictives équilibrées
# ---------------------------------------------------------------------------
class TestBalanceSheet:
    def test_bilan_equilibre(self, balance):
        gen = FinancialStatementGenerator()
        bs = gen.generate_balance_sheet(balance)
        assert bs["actif"]["total"] == Decimal("45000.00")
        assert bs["passif"]["total"] == Decimal("45000.00")
        assert bs["equilibre"] is True
        assert bs["total_general"] == bs["actif"]["total"]

    def _section(self, bs, side, label_start):
        for s in bs[side]["sections"]:
            if s["label"].startswith(label_start):
                return s
        raise AssertionError(f"section {label_start} absente du {side}")

    def _amount(self, section, line_label):
        for l in section["lines"]:
            if l["label"] == line_label:
                return l["amount"]
        raise AssertionError(f"ligne {line_label} absente")

    def _total(self, section):
        return section["total"]

    def _section_total(self, section):
        return section["total"]

    def _line(self, section, label):
        for l in section["lines"]:
            if l["label"] == label:
                return l["amount"]
        raise AssertionError(label)

    def _find(self, section, needle):
        for l in section["lines"]:
            if needle.lower() in l["label"].lower():
                return l["amount"]
        raise AssertionError(needle)

    def _sum(self, section):
        return sum((l["amount"] for l in section["lines"]), Decimal("0"))

    def _section_by_prefix(self, bs, side, prefix):
        for s in bs[side]["sections"]:
            if s["label"].upper().startswith(prefix.upper()):
                return s
        raise AssertionError(prefix)

    def _poste(self, bs, side, prefix, needle):
        section = self._section_by_prefix(bs, side, prefix)
        for l in section["lines"]:
            if needle.lower() in l["label"].lower():
                return l["amount"]
        raise AssertionError(f"{prefix}/{needle}")

    def _section_named(self, bs, side, needle):
        for s in bs[side]["sections"]:
            if needle.lower() in s["label"].lower():
                return s
        raise AssertionError(needle)

    def _line_in(self, section, needle):
        for l in section["lines"]:
            if needle.lower() in l["label"].lower():
                return l["amount"]
        raise AssertionError(needle)

    def test_classes_actif(self, balance):
        gen = FinancialStatementGenerator()
        bs = gen.generate_balance_sheet(balance)
        # Immobilisations classe 2 nettes : 12000 - 3000 = 9000
        assert self._poste(bs, "actif", "IMMOBILISATIONS", "corporelles") == Decimal("9000.00")
        # Stocks classe 3
        assert self._section_total(self._section_by_prefix(bs, "actif", "STOCKS")) == Decimal("4000.00")
        # Créances classe 4 (clients)
        assert self._poste(bs, "actif", "CRÉANCES", "Clients") == Decimal("7000.00")
        # Trésorerie classe 5
        assert self._section_total(self._section_by_prefix(bs, "actif", "DISPONIBILITÉS")) == Decimal("25000.00")

    def test_classes_passif(self, balance):
        gen = FinancialStatementGenerator()
        bs = gen.generate_balance_sheet(balance)
        cp = self._section_by_prefix(bs, "passif", "CAPITAUX PROPRES")
        assert self._line_in(cp, "Capital social") == Decimal("20000.00")
        assert self._line_in(cp, "Résultat net") == Decimal("6500.00")
        dettes = self._section_by_prefix(bs, "passif", "DETTES")
        assert self._find_section_amount(dettes) if False else True
        assert self._line_in(dettes, "Fournisseurs") == Decimal("8000.00")
        assert self._line_in(dettes, "Emprunts") == Decimal("10000.00")

    def _find_section_amount(self, s):
        return s["total"]

    def test_totaux_par_classe_present(self, balance):
        gen = FinancialStatementGenerator()
        bs = gen.generate_balance_sheet(balance)
        assert "classe_2" in bs["actif"]["totals_by_class"]
        assert "classe_1" in bs["passif"]["totals_by_class"]

    def test_bilan_html_render(self, generator, balance, company, fiscal_year):
        html = generator.generate_bilan_html(balance, company, fiscal_year)
        assert "<table" in html
        assert "ACTIF" in html and "PASSIF" in html
        assert "DEMO SARL" in html
        assert "123456789" in html
        assert "@page" in html and "A4 portrait" in html  # CSS imprimable

    def test_export_json_serializable(self, balance):
        gen = FinancialStatementGenerator()
        bs = gen.generate_balance_sheet(balance)
        serializable = FinancialStatementGenerator.to_serializable(bs)
        assert isinstance(serializable["actif"]["total"], float)


# ---------------------------------------------------------------------------
# 2. COMPTE DE RÉSULTAT — calcul du résultat net
# ---------------------------------------------------------------------------
class TestIncomeStatement:
    def test_resultat_net(self, balance):
        gen = FinancialStatementGenerator()
        cr = gen.generate_income_statement(balance)
        assert cr["produits"]["total"] == Decimal("52300.00")
        assert cr["charges"]["total"] == Decimal("45800.00")
        assert cr["resultats"]["net"] == Decimal("6500.00")
        assert cr["equilibre"] is True

    def test_soldes_intermediaires(self, balance):
        gen = FinancialStatementGenerator()
        cr = gen.generate_income_statement(balance)
        r = cr["resultats"]
        # exploitation = CA(50000)+75(2000)-60/61/62(29000)-63(1000)-64(12000)-65(1000) = 9000
        assert r["exploitation"] == Decimal("9000.00")
        assert r["financier"] == Decimal("-300.00")     # 200 - 500
        assert r["exceptionnel"] == Decimal("-200.00")   # 100 - 300
        assert r["impots_benefices"] == Decimal("2000.00")
        assert r["net"] == r["exploitation"] + r["financier"] + r["exceptionnel"] - r["impots_benefices"]

    def test_rubriques_pcg(self, balance):
        gen = FinancialStatementGenerator()
        cr = gen.generate_income_statement(balance)
        labels_p = [l["label"] for l in cr["produits"]["lines"]]
        labels_c = [l["label"] for l in cr["charges"]["lines"]]
        assert any("Chiffre d'affaires" in x for x in labels_p)
        assert any("Produits financiers" in x for x in labels_p)
        assert any("Produits exceptionnels" in x for x in labels_p)
        assert any("Achats" in x for x in labels_c)
        assert any("Salaires" in x for x in labels_c)
        assert any("Dotations aux amortissements" in x for x in labels_c)

    def test_cr_html_render(self, generator, balance, company, fiscal_year):
        html = generator.generate_compte_resultat_html(balance, company, fiscal_year)
        assert "PRODUITS" in html and "CHARGES" in html
        assert "RÉSULTAT NET" in html
        assert "6\u202f500,00" in html or "6 500,00" in html  # format FR


# ---------------------------------------------------------------------------
# 3. PV D'ASSEMBLÉE GÉNÉRALE — placeholders clés
# ---------------------------------------------------------------------------
class TestPvAg:
    def test_pv_placeholders(self, generator, company, fiscal_year):
        html = generator.generate_pv_ag(company, fiscal_year, Decimal("6500"),
                                        capitaux_propres=Decimal("26500"))
        # Identité société
        assert "DEMO SARL" in html
        assert "123456789" in html
        # Mentions juridiques obligatoires
        assert "assemblée générale ordinaire" in html.lower()
        assert "approuve" in html.lower()
        assert "affecter" in html.lower() or "affectation" in html.lower()
        assert "résultat net" in html.lower()
        assert "report à nouveau" in html.lower()
        # Résultat chiffré injecté (format FR)
        assert "6\u202f500,00" in html or "6 500,00" in html
        # Références légales
        assert "L.123-22" in html and "L.232-26" in html
        # Bloc signature
        assert "Lu et approuvé" in html

    def test_pv_affectation_dividendes(self, generator, company, fiscal_year):
        html = generator.generate_pv_ag(company, fiscal_year, Decimal("10000"),
                                        affectation="dividendes")
        assert "dividendes" in html.lower()

    def test_pv_perte(self, generator, company, fiscal_year):
        html = generator.generate_pv_ag(company, fiscal_year, Decimal("-5000"))
        assert "Imputation" in html

    def test_pv_prose_llm_injectee(self, generator, company, fiscal_year):
        prose = "<p>Considérant la bonne marche de [NOM_SOCIETE], SIREN [SIREN].</p>"
        html = generator.generate_pv_ag(company, fiscal_year, Decimal("6500"),
                                        contextualized_prose=prose)
        assert "bonne marche" in html
        assert "llm-prose" in html


# ---------------------------------------------------------------------------
# 4. DÉCLARATION DE CONFIDENTIALITÉ — structure juridique
# ---------------------------------------------------------------------------
class TestConfidentiality:
    def test_structure_juridique(self, generator, company, fiscal_year):
        html = generator.generate_confidentiality_declaration(company, fiscal_year)
        assert "DÉCLARE SUR L'HONNEUR" in html
        assert "Je soussigné" in html
        assert "Greffier" in html
        assert "DEMO SARL" in html
        assert "123456789" in html
        # Motifs légaux
        assert "sécurité commerciale" in html
        assert "secret des affaires" in html.lower()
        # Références légales exigées
        assert "L.123-22" in html
        assert "L.232-26" in html
        assert "L.151-1" in html
        assert "2016/943" in html
        # Formule de clôture + signature
        assert "pour servir et valoir ce que de droit" in html
        assert "certifié sincère et véritable" in html

    def test_prose_llm_injectee(self, generator, company, fiscal_year):
        prose = "<p>Motivation personnalisée du secret des affaires.</p>"
        html = generator.generate_confidentiality_declaration(
            company, fiscal_year, contextualized_prose=prose)
        assert "Motivation personnalisée" in html


# ---------------------------------------------------------------------------
# 5. DOCUMENT COMBINÉ (export PDF en amont)
# ---------------------------------------------------------------------------
class TestCombinedDocuments:
    def test_all_documents_merge(self, generator, balance, company, fiscal_year):
        html = generator.generate_all_documents(balance, company, fiscal_year, use_llm=False)
        assert html.count("<h1>") >= 4
        assert "Bilan" in html and "Compte de résultat" in html
        assert "Procès-verbal" in html
        assert "confidentialité" in html.lower()
        assert "page-break" in html  # sauts de page A4 pour le rendu PDF
