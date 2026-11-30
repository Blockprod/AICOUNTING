"""
AICOUNTING - Suite de tests complète (pytest)
=============================================
Couvre :
    1. Classification PCG (règles + LLM mocké, seuil needs_review < 0.90)
    2. Moteur comptable déterministe (partie double, TVA, balance)
    3. Export FEC DGFiP (17 colonnes, TAB, UTF-8 BOM, équilibre)
    4. États financiers (bilan équilibré, CR + SIG)
    5. Documents INPI (rendus Jinja2 HTML ; PDF si weasyprint dispo)
    6. API FastAPI (upload-csv, classify, validate, balance, fec, documents)

Aucun serveur Ollama requis : le LLM est mocké (patch).
Exécution :  cd backend && python -m pytest tests/ -v
"""

from __future__ import annotations

import io
import logging
import re
import types
from decimal import Decimal
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.main import app, get_engine
from app.llm_client import LLMClient
from app.services.classifier import TransactionClassifier
from app.services.accounting_engine import (
    AccountingEngine,
    UnbalancedEntryError,
    InvalidAccountError,
)
from app.services.fec_generator import FECGenerator, FEC_COLUMNS
from app.services.financial_statements import (
    generate_balance_sheet,
    generate_income_statement,
)
from app.services.inpi_documents import (
    render_bilan,
    render_compte_resultat,
    render_pv_ag,
    render_confidentialite,
)


# ===================================================================
# 1. CLASSIFICATION
# ===================================================================
class TestClassification:
    """Règles déterministes + pipeline LLM mocké."""

    def setup_method(self):
        self.clf = TransactionClassifier(auto_use_rules=True)

    @pytest.mark.parametrize("libelle,expected", [
        ("PAIEMENT CARTE AMAZON MARKETPLACE FR", "607"),
        ("VIREMENT URSSAF COTISATIONS SOCIALES", "431"),
        ("PRELEVEMENT EDF COMPTeur electricite", "6061"),
        ("CB FREE MOBILE TEL FIXE ADSL", "626"),
        ("VIR SNCF BILLET TGV PARIS LYON", "625"),
        ("PRLVT MACIF ASSURANCE PRO", "616"),
        ("CARTE EXPERTISE COMPTABLE MAITRE DURAND", "622"),
        ("VIREMENT CLIENT FACTURE 2025-045", "707"),
    ])
    def test_regles_pcg(self, libelle, expected):
        r = self.clf.classify(libelle, 100.0)
        assert r["compte_pcg"] == expected, f"{libelle} -> {r['compte_pcg']} != {expected}"
        assert r["statut"] in ("auto_validated", "needs_review")

    def test_inconnu_sous_seuil_needs_review(self):
        """Un libellé inconnu hors seuil => needs_review."""
        with patch.object(LLMClient, "classify_transaction", return_value={
            "compte_pcg": "606", "confidence": 0.72, "explication": "test",
            "modele_utilise": "mock",
        }):
            clf = TransactionClassifier(auto_use_rules=False)
            r = clf.classify("PRLVT ZZZ TRUC INCONNU", 42.0)
        assert r["compte_pcg"] == "606"
        assert r["statut"] == "needs_review"          # 0.72 < 0.90
        assert r["confidence"] == pytest.approx(0.72)

    def test_llm_haute_confiance_auto_valide(self):
        with patch.object(LLMClient, "classify_transaction", return_value={
            "compte_pcg": "607", "confidence": 0.95, "explication": "achat marchandises",
            "modele_utilise": "mock",
        }):
            clf = TransactionClassifier(auto_use_rules=False)
            r = clf.classify("ACHAT FOURNISSEUR X", 10.0)
        assert r["statut"] == "auto_validated"

    def test_batch_classification(self):
        results = self.clf.classify_transactions([
            {"id": 1, "date": "2025-03-01", "libelle": "AMAZON", "debit": 50.0, "credit": 0.0},
            {"id": 2, "date": "2025-03-02", "libelle": "URSSAF", "debit": 300.0, "credit": 0.0},
            {"id": 3, "date": "2025-03-03", "libelle": "VIR CLIENT", "debit": 0.0, "credit": 1000.0},
        ])
        assert [r["compte_pcg"] for r in results] == ["607", "431", "707"]
        assert all(r["libelle_compte"] for r in results)

    # ------------------- AJOUTS (audit sécurité/qualité) -------------------
    def test_fournisseur_marchandises_debit_607(self):
        """Un paiement fournisseur 'MARCHANDISES' (flux sortant) n'est JAMAIS
        un produit 707 : requalification en achat 607 (sinon CA surévalué)."""
        r = self.clf.classify("VIREMENT FOURNISSEUR MARCHANDISES", -250.0)
        assert r["compte_pcg"] == "607"

    def test_vente_marchandises_credit_707(self):
        """Une vente de marchandises (flux entrant) -> 707."""
        r = self.clf.classify("VENTE MARCHANDISES CLIENT", 300.0)
        assert r["compte_pcg"] == "707"


# ===================================================================
# 2. MOTEUR COMPTABLE DÉTERMINISTE
# ===================================================================
class TestAccountingEngine:
    def test_double_entry_equilibree(self):
        eng = AccountingEngine()
        e = eng.create_double_entry("607", "512", Decimal("120.00"))
        assert e.is_balanced()
        assert e.total_debit == Decimal("120.00") == e.total_credit

    def test_lignes_toujours_equilibrees(self):
        """Le moteur refuse toute écriture déséquilibrée (invariant partie double)."""
        from app.services.accounting_engine import Line
        eng = AccountingEngine()
        with pytest.raises(UnbalancedEntryError):
            eng.add_lines([
                Line(compte="607", libelle="achat", montant=Decimal("100"), sens="D"),
                Line(compte="512", libelle="banque", montant=Decimal("90"), sens="C"),
            ])

    def test_compte_invalide_rejete(self):
        eng = AccountingEngine()
        with pytest.raises(InvalidAccountError):
            eng.create_double_entry("ABC", "512", Decimal("10"))

    @pytest.mark.parametrize("rate,tva_account", [
        ("20.0", "44566"),   # déductible taux normal
        ("10.0", "44571"),   # collectée / règle AICOUNTING
        ("5.5", "44572"),
        ("2.1", "44573"),
    ])
    def test_mapping_tva(self, rate, tva_account):
        eng = AccountingEngine()
        if rate == "20.0":
            assert eng.tva_account_for_rate(rate, deductible=True) == "44566"
        else:
            assert eng.tva_account_for_rate(rate, deductible=False) == tva_account

    def test_achat_tva20(self):
        """Amazon 120 € HT @20% : 607 D 120 | 44566 D 24 | 512 C 144."""
        eng = AccountingEngine()
        e = eng.record_purchase("607", Decimal("120.00"), "20.0")
        assert e.is_balanced()
        lines = {(l.compte, l.sens): l.montant for l in e.lines}
        assert lines[("607", "D")] == Decimal("120.00")
        assert lines[("44566", "D")] == Decimal("24.00")
        assert lines[("512", "C")] == Decimal("144.00")

    def test_vente_tva20(self):
        eng = AccountingEngine()
        e = eng.record_sale("706", Decimal("500.00"), "20.0")
        lines = {(l.compte, l.sens): l.montant for l in e.lines}
        assert lines[("512", "D")] == Decimal("600.00")
        assert lines[("706", "C")] == Decimal("500.00")
        assert lines[("44571", "C")] == Decimal("100.00")

    def test_import_transactions_tva_incluse(self):
        """Dépense 120 € TTC @20% sur relevé => HT 100 + TVA 20, équilibrée."""
        eng = AccountingEngine()
        entries = eng.import_transactions([
            {"id": 1, "date": "2025-03-01", "libelle": "CB AMAZON",
             "compte_pcg": "607", "debit": 120.0, "credit": 0.0},
        ], tva_included=True, tva_rate="20.0")
        assert len(entries) == 1
        e = entries[0]
        assert e.is_balanced()
        lines = {(l.compte, l.sens): l.montant for l in e.lines}
        assert lines[("607", "D")] == Decimal("100.00")
        assert lines[("44566", "D")] == Decimal("20.00")
        assert lines[("512", "C")] == Decimal("120.00")

    def test_balance_generale_equilibree(self):
        eng = AccountingEngine()
        eng.record_purchase("607", Decimal("120.00"), "20.0")
        eng.record_sale("706", Decimal("500.00"), "20.0")
        bal = eng.generate_balance()
        assert bal["balanced"] is True
        assert bal["total_debit"] == bal["total_credit"]
        assert bal["total_debit_solde"] == bal["total_credit_solde"]
        comptes = {r["compte"] for r in bal["rows"]}
        assert {"607", "44566", "512", "706", "44571"} <= comptes

    # ------------------- AJOUTS (audit sécurité/qualité) -------------------
    def test_import_debit_credit_simultanes(self):
        """Ligne bancaire avec débit ET crédit : flux net au sens majoritaire,
        et transaction soldée D=C ignorée mais comptabilisée (nb_soulees)."""
        eng = AccountingEngine()
        # Cas 1 : débit 50 / crédit 30 -> écriture nette 20.00 au débit
        entries = eng.import_transactions([
            {"id": 1, "date": "2025-03-01", "libelle": "REMBOURSEMENT PARTIEL",
             "compte_pcg": "607", "debit": 50.0, "credit": 30.0},
        ], tva_included=False)
        assert len(entries) == 1
        e = entries[0]
        assert e.is_balanced()
        lines = {(l.compte, l.sens): l.montant for l in e.lines}
        assert lines[("607", "D")] == Decimal("20.00")
        assert lines[("512", "C")] == Decimal("20.00")

        # Cas 2 : débit 100 / crédit 100 -> aucune écriture, compteur nb_soulees
        eng2 = AccountingEngine()
        entries2 = eng2.import_transactions([
            {"id": 2, "date": "2025-03-02", "libelle": "OPERATION SOLEE",
             "compte_pcg": "607", "debit": 100.0, "credit": 100.0},
        ], tva_included=False)
        assert entries2 == []
        assert eng2.import_stats["nb_soulees"] == 1

    def test_compte_invalide_ignore_sans_exception(self):
        """Un compte PCG pollué ne doit plus déclencher d'exception (HTTP 500) :
        la transaction est ignorée et comptabilisée dans import_stats."""
        eng = AccountingEngine()
        entries = eng.import_transactions([
            {"id": 1, "date": "2025-03-01", "libelle": "CB AMAZON",
             "compte_pcg": "Compte 44566", "debit": 120.0, "credit": 0.0},
        ])
        assert entries == []
        assert eng.import_stats["nb_comptes_invalides"] == 1
        assert eng.import_stats["nb_lues"] == 1

    def test_achat_tva10_deductible_44566(self):
        """Règle AICOUNTING : TVA déductible 10% -> compte 44566 (pas 44567)."""
        eng = AccountingEngine()
        e = eng.record_purchase("607", Decimal("200.00"), "10.0")
        lines = {(l.compte, l.sens): l.montant for l in e.lines}
        assert lines[("44566", "D")] == Decimal("20.00")
        assert ("44567", "D") not in lines
        assert eng.tva_account_for_rate("10.0", deductible=True) == "44566"
        assert eng.tva_account_for_rate("5.5", deductible=True) == "44566"
        assert eng.tva_account_for_rate("2.1", deductible=True) == "44566"


# ===================================================================
# 3. FEC DGFiP
# ===================================================================
class TestFEC:
    def make_engine(self):
        eng = AccountingEngine()
        eng.record_purchase("607", Decimal("100.00"), "20.0", date="2025-03-01",
                            piece="FAC-AMZ-001", libelle="Amazon")
        eng.record_sale("706", Decimal("1000.00"), "20.0", date="2025-03-15",
                        piece="FAC-CLI-010", libelle="Client DUPONT")
        return eng

    def test_structure_17_colonnes_tab(self):
        fec = FECGenerator().generate(self.make_engine())
        # splitlines() gère \r\n / \n / \r ; pas de strip() pour ne pas
        # rogner les 3 dernières colonnes vides (Lettre...NumCheque).
        lines = [ln for ln in fec.splitlines() if ln != ""]
        assert lines[0].split("\t") == FEC_COLUMNS
        assert len(FEC_COLUMNS) == 17
        for row in lines[1:]:
            assert len(row.split("\t")) == 17

    def test_utf8_bom(self):
        raw = FECGenerator().generate_bytes(self.make_engine())
        assert raw.startswith(b"\xef\xbb\xbf")           # BOM UTF-8
        assert b"\t" in raw                              # séparateur TAB

    def test_dates_jjmmaaaa(self):
        fec = FECGenerator().generate(self.make_engine())
        rows = [r.split("\t") for r in [ln for ln in fec.splitlines() if ln != ""][1:]]
        assert all(len(r[3]) == 8 and r[3].isdigit() for r in rows)
        assert rows[0][3] == "01032025"

    def test_fec_equilibre_et_validation(self):
        fec = FECGenerator().generate(self.make_engine())
        # NB : ne PAS appeler fec.strip() avant validate() : str.strip()
        # rogne les tabulations finales des 3 dernières colonnes vides
        # (BaseObligationsDeclarees, DateCheque, NumCheque) de la derniere
        # ligne -> fausse erreur "14 colonnes au lieu de 17".
        # validate() utilise splitlines() et gere deja \r\n / \n / \r.
        v = FECGenerator.validate(fec)
        assert v["ok"], v["erreurs"]
        assert v["total_debit"] == v["total_credit"]
        assert v["nb_lignes"] == 6      # 3 lignes x 2 écritures

    def test_piece_justificative_non_vide(self):
        fec = FECGenerator().generate(self.make_engine())
        rows = [r.split("\t") for r in [ln for ln in fec.splitlines() if ln != ""][1:]]
        assert all(r[4] for r in rows)


# ===================================================================
# 4. ÉTATS FINANCIERS
# ===================================================================
class TestFinancialStatements:
    def make_engine(self):
        eng = AccountingEngine()
        # Capital apporté + trésorerie (écriture d'inventaire simplifiée)
        eng.create_double_entry("512", "101", Decimal("10000.00"), date="2025-01-01",
                                libelle="Apport capital")
        eng.record_sale("706", Decimal("5000.00"), "20.0", date="2025-06-01",
                        libelle="Ventes prestations")
        eng.record_purchase("607", Decimal("2000.00"), "20.0", date="2025-06-10",
                            libelle="Achats")
        eng.record_purchase("6061", Decimal("500.00"), "20.0", date="2025-06-15",
                            libelle="EDF")
        return eng

    def test_compte_resultat(self):
        cr = generate_income_statement(self.make_engine())
        assert cr["total_produits"] == "5000.00"
        assert cr["total_charges"] == "2500.00"     # 2000 + 500 HT
        assert cr["resultat"] == "2500.00"
        assert cr["benefice"] is True
        sig = cr["sig_detaillee"]
        assert sig["ventes_ht"] == "5000.00"
        assert sig["excedent_brut_exploitation"] == "2500.00"
        # Le « seuil d'imputation de rémunération du dirigeant » inventé a
        # été retiré (S1.4) : aucune clé « sig » ne doit réapparaître.
        assert "sig" not in cr

    def test_bilan_equilibre(self):
        bilan = generate_balance_sheet(self.make_engine())
        assert bilan["equilibre"] is True, bilan
        assert bilan["total_actif"] == bilan["total_passif"]
        assert bilan["resultat_net"] == "2500.00"
        postes_actif = {r["poste"] for r in bilan["actif"]}
        assert any("Disponibilités" in p for p in postes_actif)


# ===================================================================
# 5. DOCUMENTS INPI (Jinja2)
# ===================================================================
class TestInpiDocuments:
    COMPANY = {"name": "TEST CO", "legal_form": "SAS", "capital": "1000",
               "address": "1 rue Test", "city": "Paris", "rcs": "B 123 456"}
    FY = {"label": "Exercice 2025", "start_date": "2025-01-01", "end_date": "2025-12-31"}

    def setup_method(self):
        eng = AccountingEngine()
        eng.create_double_entry("512", "101", Decimal("10000.00"), date="2025-01-01")
        eng.record_sale("706", Decimal("5000.00"), "20.0", date="2025-06-01")
        eng.record_purchase("607", Decimal("2000.00"), "20.0", date="2025-06-10")
        self.bilan = generate_balance_sheet(eng)
        self.cr = generate_income_statement(eng)

    def test_html_bilan(self):
        html = render_bilan(self.bilan, self.COMPANY, self.FY)
        assert "<!DOCTYPE html>" in html
        # Templates « premium » : texte en casse normale, majuscules par CSS
        # (text-transform) -> comparaison insensible à la casse.
        up = html.upper()
        assert "TEST CO" in html and "ACTIF" in up and "PASSIF" in up
        assert "@media print" in html and "size: A4" in html

    def test_html_compte_resultat(self):
        html = render_compte_resultat(self.cr, self.COMPANY, self.FY)
        up = html.upper()
        assert "PRODUITS" in up and "CHARGES" in up and "SIG" in html

    def test_html_pv_ag(self):
        html = render_pv_ag(self.bilan, self.cr, self.COMPANY, self.FY)
        assert "ASSEMBLÉE GÉNÉRALE" in html.upper()
        assert "Première résolution" in html and "Quatrième résolution" in html
        # Données injectées, au format français de la macro eur (S4.5).
        assert "5 000,00" in html or "2 500,00" in html

    def test_html_confidentialite(self):
        html = render_confidentialite(self.COMPANY, self.FY)
        assert "CONFIDENTIEL" in html.upper()
        assert "secret des affaires" in html.lower()
        assert "RGPD" in html

    def test_pdf_export_si_weasyprint(self):
        try:
            import weasyprint  # noqa: F401
        except (OSError, ImportError):
            pytest.skip("GTK3 non installé sur ce système")
        from app.services.inpi_documents import html_to_pdf
        pdf = html_to_pdf(render_bilan(self.bilan, self.COMPANY, self.FY))
        assert pdf.startswith(b"%PDF")
        assert len(pdf) > 1000

    def test_html_to_pdf_fallback(self, monkeypatch):
        """WeasyPrint indisponible (OSError GTK3/Windows simulé) -> repli
        xhtml2pdf : html_to_pdf retourne des bytes non vides au format PDF."""
        pytest.importorskip("xhtml2pdf", reason="repli xhtml2pdf non installé")
        import sys

        import app.services.inpi_documents as mod

        class _BrokenWeasyPrint:
            """Lève OSError à l'import, comme sous Windows sans libgobject."""

            def __init__(self, *a, **kw):
                raise OSError("cannot load library 'libgobject-2.0-0'")

        fake = types.ModuleType("weasyprint")
        fake.HTML = _BrokenWeasyPrint
        monkeypatch.setitem(sys.modules, "weasyprint", fake)

        pdf = mod.html_to_pdf("<html><body><h1>AICOUNTING</h1>"
                              "<table><tr><td>Actif</td><td>1 000</td></tr>"
                              "</table></body></html>")
        assert isinstance(pdf, bytes)
        assert pdf  # non vide
        assert pdf.startswith(b"%PDF")

    # ------------------- RÉGRESSION ANTI-TRONCATURE -------------------
    _CSS_LEAK_RE = re.compile(r"[.#][\w-]+\s*\{[^}]*\b[\w-]+\s*:", re.S)

    @classmethod
    def _pdf_visible_text(cls, pdf: bytes) -> str:
        """Texte VISIBLE du PDF (rendu sur page), via pypdf.

        Le contenu des balises <style> est stocké par Chromium dans une
        annotation « /Text » (bulle d'information, invisible à l'impression)
        rattachée aux pages : on n'extrait que le flux de contenu des pages
        pour ne tester QUE le texte réellement rendu.
        """
        from pypdf import PdfReader
        from pypdf.generic import ContentStream

        reader = PdfReader(io.BytesIO(pdf))
        chunks = []
        for page in reader.pages:
            text = ""
            try:  # extraction robuste : flux de contenu uniquement (pas d'annotations)
                stream = page.get_contents()
                if stream is not None:
                    text = ContentStream(stream, reader).get_text()
            except Exception:
                pass
            if not text:
                text = page.extract_text() or ""
            chunks.append(text)
        return "\n".join(chunks)

    def test_pdf_non_tronques(self):
        """Régression anti-troncature (bug xhtml2pdf, retiré du projet).

        Chaque document PDF doit être COMPLET et identique à l'aperçu HTML :
          - en-tête société présent (« MA SOCIETE ») ;
          - titre du document présent ;
          - fin de document présente (« Le Président » ou « Signature ») ;
          - AUCUNE fuite de CSS brut dans le texte visible
            (« .conf-block », « { text-align »).
        Moteur : WeasyPrint si dispo, sinon Chromium/Playwright. Si aucun
        moteur n'est installé -> skip (le 503 API est testé par ailleurs).
        """
        pytest.importorskip("pypdf", reason="pypdf requis pour extraire le texte PDF")
        from app.services.inpi_documents import html_to_pdf

        company = {**self.COMPANY, "name": "MA SOCIETE"}
        documents = {
            "bilan": (render_bilan(self.bilan, company, self.FY),
                      ("BILAN",)),
            "compte_resultat": (render_compte_resultat(self.cr, company, self.FY),
                                ("COMPTE DE RÉSULTAT", "Compte de résultat")),
            "pv_ag": (render_pv_ag(self.bilan, self.cr, company, self.FY),
                      ("Première résolution",)),
            "confidentialite": (render_confidentialite(company, self.FY),
                                ("confidentialité",)),
        }
        for name, (html, title_variants) in documents.items():
            try:
                pdf = html_to_pdf(html)
            except RuntimeError:
                pytest.skip("aucun moteur PDF")
            assert pdf.startswith(b"%PDF"), f"{name}: pas un PDF"
            text = self._pdf_visible_text(pdf)
            # En-tête complet présent (pas de démarrage mid-document)
            assert "MA SOCIETE" in text, f"{name}: en-tête société absent (tronqué ?)"
            # Titre du document (insensible à la casse : « Bilan » rendu tel quel)
            assert any(t.upper() in text.upper() for t in title_variants), \
                f"{name}: titre {title_variants} absent (tronqué ?)"
            # Fin du document (zone de signature)
            assert ("Le Président" in text) or ("Signature" in text), \
                f"{name}: fin de document absente (tronqué ?)"
            # Aucune fuite de CSS brut dans le texte visible
            assert ".conf-block" not in text, f"{name}: fuite CSS (.conf-block)"
            assert "{ text-align" not in text, f"{name}: fuite CSS ({{ text-align)"
            assert not self._CSS_LEAK_RE.search(text), \
                f"{name}: sélecteur/règle CSS visible dans le texte"


# ===================================================================
# 6. API FASTAPI (end-to-end, LLM mocké par règles)
# ===================================================================
CSV_SAMPLE = (
    "Date;Libellé;Débit;Crédit\n"
    "01/03/2025;PAIEMENT CARTE AMAZON;120,00;\n"
    "05/03/2025;VIREMENT URSSAF COTISATION;;300,00\n"
    "10/03/2025;VIR CLIENT FACTURE 045;;1500,00\n"
)


@pytest.fixture(scope="class")
def client():
    with TestClient(app) as c:
        yield c


class TestAPI:
    def test_health(self, client):
        r = client.get("/health")
        assert r.status_code == 200
        assert "ollama_reachable" in r.json()

    def test_upload_csv_ok(self, client):
        r = client.post("/api/v1/upload-csv",
                        files={"file": ("bank.csv", CSV_SAMPLE.encode("utf-8"), "text/csv")})
        assert r.status_code == 200
        body = r.json()
        assert body["nb_transactions"] == 3
        assert body["total_debit"] == 120.0
        assert body["total_credit"] == 1800.0
        assert body["transactions"][0]["date"] == "2025-03-01"

    def test_upload_csv_invalid_format(self, client):
        r = client.post("/api/v1/upload-csv",
                        files={"file": ("bad.csv", b"a;b;c\n1;2;3", "text/csv")})
        assert r.status_code == 422
        assert "manquantes" in r.json()["detail"].lower() or "Colonnes" in r.json()["detail"]

    def test_classify_endpoint(self, client):
        txs = [{"id": 1, "date": "2025-03-01", "libelle": "CB AMAZON", "debit": 120.0,
                "credit": 0.0, "montant": -120.0}]
        r = client.post("/api/v1/classify", json={"transactions": txs})
        assert r.status_code == 200
        res = r.json()["results"][0]
        assert res["compte_pcg"] == "607"
        assert res["statut"] in ("auto_validated", "needs_review")

    def test_classify_progress_idle(self, client):
        """GET /api/v1/classify/progress au repos -> running False, percent 0.

        L'état étant un module global persistant (app locale mono-utilisateur),
        on le remet à zéro pour simuler l'état « jamais de classification » :
        le endpoint doit alors répondre running=False et percent=0.
        """
        from app.main import _CLASSIFY_PROGRESS
        _CLASSIFY_PROGRESS.update({"total": 0, "done": 0, "running": False})
        r = client.get("/api/v1/classify/progress")
        assert r.status_code == 200
        body = r.json()
        assert set(body.keys()) == {"running", "total", "done", "percent"}
        assert body["running"] is False
        assert body["percent"] == 0
        assert isinstance(body["total"], int)
        assert isinstance(body["done"], int)

    def test_validate_then_balance_then_fec(self, client):
        engine = get_engine()
        engine.reset()
        txs = [
            {"id": 1, "date": "2025-03-01", "libelle": "CB AMAZON", "debit": 120.0,
             "credit": 0.0, "montant": -120.0, "compte_pcg": "607"},
            {"id": 2, "date": "2025-03-10", "libelle": "VIR CLIENT", "debit": 0.0,
             "credit": 1500.0, "montant": 1500.0, "compte_pcg": "707"},
        ]
        r = client.post("/api/v1/transactions/validate",
                        json={"transactions": [{"id": 1}, {"id": 2}], "source": txs})
        assert r.status_code == 200
        assert r.json()["entries_created"] == 2
        assert r.json()["journal_balanced"] is True

        bal = client.get("/api/v1/balance").json()
        assert bal["balance"]["balanced"] is True

        fec = client.get("/api/v1/export/fec")
        assert fec.status_code == 200
        assert fec.content.startswith(b"\xef\xbb\xbf")            # BOM
        text = fec.content.decode("utf-8-sig")
        assert text.splitlines()[0].count("\t") == 16              # 17 colonnes

    def test_validate_frontend_payload(self, client):
        """Rejoue le payload EXACT de frontend/src/lib/api.ts ::
        validateTransactions() — items enrichis (date/libelle/debit/credit),
        SANS champ 'source'. Le backend doit créer les écritures (bug
        précédent : entries_created=0 car seuls les champs 'source' étaient
        exploités)."""
        engine = get_engine()
        engine.reset()
        payload = {
            "transactions": [
                {"id": 1, "date": "2025-03-01", "libelle": "CB AMAZON",
                 "debit": 120.0, "credit": 0.0, "compte_pcg": "607"},
                {"id": 2, "date": "2025-03-08",
                 "libelle": "VIREMENT CLIENT FACTURE 2025-045",
                 "debit": 0.0, "credit": 1500.0, "compte_pcg": "707"},
            ]
        }
        r = client.post("/api/v1/transactions/validate", json=payload)
        assert r.status_code == 200
        body = r.json()
        assert body["entries_created"] >= 2          # le bug actuel donne 0
        assert body["journal_balanced"] is True

        bal = client.get("/api/v1/balance").json()
        assert bal["balance"]["balanced"] is True

        fec = client.get("/api/v1/export/fec")
        assert fec.status_code == 200
        assert len(fec.content) > 0
        text = fec.content.decode("utf-8-sig")
        lines = [l for l in text.splitlines() if l.strip()][1:]  # hors en-tête
        total_debit = total_credit = 0.0
        for line in lines:
            cols = line.split("\t")
            assert len(cols) == 17
            total_debit += float(cols[9].replace(",", "."))   # MontantDebit
            total_credit += float(cols[10].replace(",", "."))  # MontantCredit
        assert round(total_debit, 2) == round(total_credit, 2)   # ΣD == ΣC

    def test_balance_contrat_complet(self, client):
        """Contrat GET /api/v1/balance : is_balanced (bool, comparaison DECIMAL),
        total_debit/total_credit (chaînes "x.xx"), empty — le frontend ne doit
        JAMAIS recevoir is_balanced absent/falsy sur un journal équilibré."""
        engine = get_engine()

        # ---- Application neuve (moteur vide) : empty=True ET is_balanced=True
        engine.reset()
        r = client.get("/api/v1/balance")
        assert r.status_code == 200
        body = r.json()
        for field in ("status", "balance", "par_classe", "nb_ecritures",
                      "total_debit", "total_credit", "is_balanced", "empty"):
            assert field in body, f"champ manquant dans /api/v1/balance : {field}"
        assert body["empty"] is True
        assert body["is_balanced"] is True          # un journal vide est équilibré
        assert body["nb_ecritures"] == 0
        assert body["total_debit"] == body["total_credit"] == "0.00"

        # ---- Après validate (payload EXACT du frontend, sans 'source')
        payload = {
            "transactions": [
                {"id": 1, "date": "2025-03-01", "libelle": "CB AMAZON",
                 "debit": 120.0, "credit": 0.0, "compte_pcg": "607"},
                {"id": 2, "date": "2025-03-08",
                 "libelle": "VIREMENT CLIENT FACTURE 2025-045",
                 "debit": 0.0, "credit": 1500.0, "compte_pcg": "707"},
            ]
        }
        v = client.post("/api/v1/transactions/validate", json=payload)
        assert v.status_code == 200
        assert v.json()["entries_created"] >= 2

        r = client.get("/api/v1/balance")
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "success"
        assert body["empty"] is False
        assert body["is_balanced"] is True           # plus jamais de faux négatif
        assert isinstance(body["is_balanced"], bool)
        # Chaînes identiques issues du moteur Decimal (jamais de float).
        assert body["total_debit"] == body["total_credit"]
        assert body["nb_ecritures"] == len(engine.entries) > 0
        # Cohérence avec les totaux du bloc balance lui-même.
        assert body["balance"]["balanced"] is True
        assert Decimal(body["total_debit"]) > Decimal("0")

    def test_documents_endpoints(self, client):
        for path in ("/api/v1/documents/balance-sheet",
                     "/api/v1/documents/income-statement"):
            r = client.get(path)
            assert r.status_code == 200, path
            assert "text/html" in r.headers["content-type"]
            assert "@media print" in r.text

        r = client.get("/api/v1/documents/pv-ag?use_llm=false")
        assert r.status_code == 200
        assert "ASSEMBLÉE GÉNÉRALE" in r.text.upper()

        r = client.get("/api/v1/documents/confidentiality?use_llm=false")
        assert r.status_code == 200
        assert "CONFIDENTIEL" in r.text.upper()

    def test_document_pdf_format(self, client):
        try:
            import weasyprint  # noqa: F401
        except (OSError, ImportError):
            pytest.skip("GTK3 non installé sur ce système")
        r = client.get("/api/v1/documents/balance-sheet?format=pdf")
        assert r.status_code == 200
        assert r.content.startswith(b"%PDF")

    # ------------------- DURCISSEMENT SÉCURITÉ (4 tests) -------------------
    def test_auth_middleware_rejet_sans_token(self, client, monkeypatch):
        """Middleware Bearer : 401 sans token / mauvais token, 200 avec le bon,
        routes publiques exemptées, preflight CORS (OPTIONS) jamais bloqué."""
        import app.main as main_mod
        monkeypatch.setattr(main_mod, "API_TOKEN", "test-token-123")
        txs = [{"id": 1, "date": "2025-03-01", "libelle": "CB AMAZON",
                "debit": 10.0, "credit": 0.0, "montant": -10.0}]
        payload = {"transactions": txs}

        # Sans header Authorization -> 401
        r = client.post("/api/v1/classify", json=payload)
        assert r.status_code == 401

        # Mauvais token -> 401
        r = client.post("/api/v1/classify", json=payload,
                        headers={"Authorization": "Bearer mauvais-token"})
        assert r.status_code == 401

        # Bon token -> 200
        r = client.post("/api/v1/classify", json=payload,
                        headers={"Authorization": "Bearer test-token-123"})
        assert r.status_code == 200

        # /health est dans PUBLIC_PATHS -> accessible sans token
        r = client.get("/health")
        assert r.status_code == 200

        # OPTIONS (preflight CORS) jamais soumis à l'auth
        r = client.options("/api/v1/classify")
        assert r.status_code != 401

    def test_upload_csv_trop_volumineux(self, client, monkeypatch):
        """Lecture bornée file.read(max_bytes+1) : MAX_UPLOAD_SIZE_MB=0 lu à
        chaque requête (os.getenv dans upload_csv) -> tout fichier > 0 octet => 413."""
        monkeypatch.setenv("MAX_UPLOAD_SIZE_MB", "0")
        r = client.post(
            "/api/v1/upload-csv",
            files={"file": ("bank.csv", CSV_SAMPLE.encode("utf-8"), "text/csv")},
        )
        assert r.status_code == 413

    def test_upload_csv_filename_sanitise(self, client):
        """Path traversal dans le filename neutralisé par safe_name() :
        ni '/', ni '\\', ni '..' dans le champ 'filename' de la réponse."""
        csv_bytes = CSV_SAMPLE.replace("\n", "\r\n").encode("utf-8")
        r = client.post(
            "/api/v1/upload-csv",
            files={"file": ("../../../etc/passwd.csv", csv_bytes, "text/csv")},
        )
        assert r.status_code == 200
        name = r.json()["filename"]
        assert "/" not in name
        assert "\\" not in name
        assert ".." not in name

    def test_cors_origine_validee(self, caplog):
        """_validate_cors_origins() : '*' rejeté (allow_credentials=True) avec
        log CRITICAL + fallback localhost ; liste multi-origines conservée."""
        from app.main import _validate_cors_origins

        with caplog.at_level(logging.CRITICAL, logger="aiccounting.api"):
            origins = _validate_cors_origins("*")
        assert origins == ["http://localhost:3000"]
        assert any(rec.levelno == logging.CRITICAL for rec in caplog.records)

        origins = _validate_cors_origins(
            "http://localhost:3000, https://app.exemple.fr"
        )
        assert origins == ["http://localhost:3000", "https://app.exemple.fr"]


# ---------------------------------------------------------------------------
# Sanitization LLM (P0 #5) — regex comptes PCG 2..8 chiffres + fallback forcé
# ---------------------------------------------------------------------------
class TestSanitize:
    """Tests de _sanitize_result : robustesse face aux sorties LLM polluées."""

    def test_sanitize_accepte_compte_5_chiffres(self):
        # "Compte 44566" (sous-compte TVA, 5 chiffres) ne doit plus être pollué/rejeté
        res = LLMClient._sanitize_result({"compte": "44566", "confidence": 0.9})
        assert res["compte"] == "44566"

    def test_sanitize_rejette_compte_trop_long(self):
        # > 6 caractères => résultat vide pour forcer le fallback / needs_review
        res = LLMClient._sanitize_result({"compte": "123456789", "confidence": 0.9})
        assert res["compte"] == ""

    def test_sanitize_normalise_compte_3_chiffres(self):
        # Texte pollution "Compte 607" => numéro normalisé "607"
        res = LLMClient._sanitize_result({"compte": "Compte 607", "confidence": 0.95})
        assert res["compte"] == "607"


# ===================================================================
# 8. BRANDING « PAGE PATRON » (ajouts — société + logo + en-têtes PDF)
# ===================================================================
class TestCompanyBranding:
    """Enregistrement société + logo, GET/POST /documents/company,
    en-tête brandé de page 1 dans les templates, html_to_pdf sans brand."""

    LOGO = "data:image/png;base64,AAAA"

    def _company_payload(self):
        return {
            "name": "BRAND CO", "legal_form": "SAS", "capital": "2000.00",
            "address": "9 avenue Test", "city": "Nantes", "rcs": "B 777 888",
            "siret": "98765432100012", "vat_number": "FR40987654321",
            "manager": "M. Test", "logo_data_uri": self.LOGO,
        }

    def test_post_company_avec_logo_200(self, client):
        r = client.post("/api/v1/documents/company", json=self._company_payload())
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "success"

    def test_get_company_retourne_nom_et_logo(self, client):
        client.post("/api/v1/documents/company", json=self._company_payload())
        r = client.get("/api/v1/documents/company")
        assert r.status_code == 200
        c = r.json()["company"]
        assert c["name"] == "BRAND CO"
        assert c["logo_data_uri"] == self.LOGO

    def test_post_logo_trop_gros_422(self, client):
        payload = self._company_payload()
        # Data URI > 1 Mo (le backend rejette via field_validator -> 422)
        payload["logo_data_uri"] = "data:image/png;base64," + "A" * 1_100_000
        r = client.post("/api/v1/documents/company", json=payload)
        assert r.status_code == 422
        detail = str(r.json().get("detail", "")).lower()
        assert "logo" in detail or "1 mo" in detail.replace(" ", "")

    def test_render_bilan_nom_seul_logo_dans_entete_pdf(self):
        """En-tête minimal (exigence propriétaire, _brand_header.html) : l'aperçu
        HTML n'affiche que le NOM ; le logo figure dans l'en-tête des PDF
        (build_brand). Confirmé par l'utilisateur lors de l'étape S4.5."""
        from app.services.inpi_documents import build_brand
        eng = AccountingEngine()
        eng.create_double_entry("512", "101", Decimal("10000.00"), date="2025-01-01")
        bilan = generate_balance_sheet(eng)
        company = {"name": "BRAND CO", "logo_data_uri": self.LOGO}
        html = render_bilan(bilan, company)
        assert "BRAND CO" in html
        assert self.LOGO not in html
        assert self.LOGO in build_brand(company)["header_chromium"]

    def test_render_bilan_sans_logo_nom_seul(self):
        """Sans logo : le nom seul, sans monogramme (en-tête minimal)."""
        eng = AccountingEngine()
        bilan = generate_balance_sheet(eng)
        html = render_bilan(bilan, {"name": "ZETA", "logo_data_uri": ""})
        assert "ZETA" in html
        assert ">ZE<" not in html

    def test_html_to_pdf_sans_brand_regression(self):
        """html_to_pdf(html) SANS brand fonctionne toujours (régression)."""
        from app.services.inpi_documents import html_to_pdf
        eng = AccountingEngine()
        bilan = generate_balance_sheet(eng)
        html = render_bilan(bilan, {"name": "PDF CO"})
        try:
            pdf = html_to_pdf(html)
        except RuntimeError:
            pytest.skip("Aucun moteur PDF disponible (ni weasyprint ni chromium)")
        assert pdf.startswith(b"%PDF")
        assert len(pdf) > 1000

    def test_build_brand_structure(self):
        """build_brand renvoie header/footer Chromium (styles INLINE) + CSS WeasyPrint."""
        from app.services.inpi_documents import build_brand
        b = build_brand(self._company_payload())
        assert b is not None
        assert set(b) == {"header_chromium", "footer_chromium", "css_weasyprint"}
        # header : styles inline uniquement + img data-URI si logo
        assert 'style="' in b["header_chromium"]
        assert self.LOGO in b["header_chromium"]
        assert "class=\"pageNumber\"" in b["footer_chromium"]
        assert "class=\"totalPages\"" in b["footer_chromium"]
        assert "@top-center" in b["css_weasyprint"]
        assert "counter(page)" in b["css_weasyprint"]
        assert "Page" in b["footer_chromium"]


# ===================================================================
# 7. PERSISTANCE SQLite (SQL quoté, roundtrip, réhydratation moteur)
# ===================================================================
class TestPersistenceSQLite:
    """Régression « near "Transaction": syntax error » (mot réservé SQLite) :
    le fallback aiosqlite doit créer le schéma avec des identifiants QUOTÉS,
    persister les écritures et réhydrater le moteur au démarrage."""

    @staticmethod
    def _fresh_db(tmp_path):
        """Nouvelle DatabaseService pointée sur une base SQLite temporaire."""
        from app.models.database import DatabaseService
        svc = DatabaseService.__new__(DatabaseService)   # contourne le singleton
        svc._initialized = True
        url = f"file:{tmp_path / 'test.db'}"
        svc.url = url
        svc.path = tmp_path / "test.db"
        svc.prisma = None
        svc._aiosqlite = None
        svc.mode = "uninitialized"
        return svc

    def test_db_init_sql_quote(self, tmp_path):
        """init_db() sur base temporaire ne lève AUCUNE exception et crée
        toutes les tables attendues — dont "Transaction" (mot réservé)."""
        import asyncio
        from app.models.database import SQL_SCHEMA

        async def _run():
            svc = self._fresh_db(tmp_path)
            await svc.connect()          # ancien bug : OperationalError ici
            try:
                rows = await svc.fetch_all(
                    "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
                tables = {r["name"] for r in rows}
                health = await svc.health()
            finally:
                await svc.disconnect()
            return tables, health

        assert "Transaction" not in SQL_SCHEMA.replace('"Transaction"', "")
        tables, health = asyncio.run(_run())
        assert {"Company", "FiscalYear", "Transaction", "JournalEntry",
                "EntryLine", "Account"} <= tables, f"tables manquantes : {tables}"
        assert health["connected"] is True
        assert health["mode"] in ("aiosqlite", "prisma")

    def test_persistence_roundtrip(self, tmp_path):
        """save_transactions + save_journal_entries puis load_entries() ->
        même nombre d'écritures et totaux Decimal identiques (canonicalisés)."""
        import asyncio
        from decimal import Decimal
        from app.services.accounting_engine import AccountingEngine

        engine = AccountingEngine()
        engine.import_transactions([
            {"id": 1, "date": "2025-03-01", "libelle": "CB AMAZON",
             "debit": 120.0, "credit": 0.0, "compte_pcg": "607"},
            {"id": 2, "date": "2025-03-10", "libelle": "VIR CLIENT",
             "debit": 0.0, "credit": 1500.0, "compte_pcg": "707"},
        ])

        async def _run():
            svc = self._fresh_db(tmp_path)
            await svc.connect()
            try:
                company = await svc.upsert_company({"name": "TEST CO"})
                n_tx = await svc.save_transactions(company["id"], [
                    {"date": "2025-03-01", "libelle": "CB AMAZON", "debit": 120.0,
                     "credit": 0.0, "montant": -120.0, "compte_pcg": "607"},
                ])
                assert n_tx == 1
                assert len(await svc.list_transactions(company["id"])) == 1
                await svc.save_journal_entries(engine.entries, company["id"])
                return await svc.load_entries()
            finally:
                await svc.disconnect()

        rows = asyncio.run(_run())
        assert len(rows) == len(engine.entries)
        # Montants renvoyés en chaînes Decimal canoniques (jamais de float brut)
        for r in rows:
            assert isinstance(r["total_debit"], str) and "." in r["total_debit"]
            assert all(isinstance(l["montant"], str) for l in r["lines"])
        td = sum((Decimal(r["total_debit"]) for r in rows), Decimal("0.00"))
        tc = sum((Decimal(r["total_credit"]) for r in rows), Decimal("0.00"))
        assert td == sum(e.total_debit for e in engine.entries)
        assert tc == sum(e.total_credit for e in engine.entries)
        assert td == tc  # partie double conservée après roundtrip

    def test_engine_hydrate(self):
        """engine neuf + hydrate(rows fixture) -> écritures présentes et balance
        équilibrée ; une écriture déséquilibrée est ignorée SANS exception."""
        from app.services.accounting_engine import AccountingEngine

        rows = [
            {"numero": 1, "date": "2025-03-01", "piece": "CSV-1", "libelle": "CB AMAZON",
             "total_debit": "120.00", "total_credit": "120.00",
             "lines": [
                 {"compte": "607", "libelle": "CB AMAZON", "sens": "D", "montant": "100.00"},
                 {"compte": "44566", "libelle": "TVA déductible 20.0%", "sens": "D", "montant": "20.00"},
                 {"compte": "512", "libelle": "CB AMAZON", "sens": "C", "montant": "120.00"},
             ]},
            # Écriture déséquilibrée (ΣD=50 != ΣC=49.99) -> doit être ignorée
            {"numero": 2, "date": "2025-03-02", "piece": "CSV-2", "libelle": "Cassée",
             "total_debit": "50.00", "total_credit": "49.99",
             "lines": [
                 {"compte": "606", "libelle": "Cassée", "sens": "D", "montant": "50.00"},
                 {"compte": "512", "libelle": "Cassée", "sens": "C", "montant": "49.99"},
             ]},
        ]
        engine = AccountingEngine()
        n = engine.hydrate(rows)
        assert n == 1, "l'écriture déséquilibrée doit être ignorée sans exception"
        assert len(engine.entries) == 1
        e = engine.entries[0]
        assert e.total_debit == Decimal("120.00") == e.total_credit
        assert e.is_balanced()
        assert all(isinstance(l.montant, Decimal) for l in e.lines)
        # Balance Générale cohérente après réhydratation
        bal = engine.generate_balance()
        assert bal["balanced"] is True
        assert Decimal(bal["total_debit"]) == Decimal("120.00")
        # Le compteur suit le max des numeros -> pas de collision ensuite
        new = engine.create_double_entry("607", "512", Decimal("10.00"), date="2025-03-03")
        assert new.numero > 1


# ===================================================================
# 9. IMPRESSION PDF : EN-TÊTE MINIMAL, PIED UNIQUE, TYPO SANS ARTÉFACTS
#    (AJOUTS uniquement — aucun test existant modifié)
# ===================================================================
class TestPrintQuality:
    """Exigence propriétaire : en-tête de page PDF = logo + nom UNIQUEMENT,
    pied de page unique « Page N/M », aucun mot cassé (police Arial, pas
    d'Inter / synthetic bold), aucune ligne de footer in-flow."""

    LOGO = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAf"
            "FcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
    COMPANY = {
        "name": "MA SOCIETE TEST", "legal_form": "SAS", "capital": "5000.00",
        "address": "24 rue du Faubourg Saint-Honoré", "city": "Lyon",
        "rcs": "B 555 111 222", "siret": "55511122200033",
        "vat_number": "FR12345678901", "manager": "Mme Dupont",
        "logo_data_uri": LOGO,
    }

    @staticmethod
    def _bilan():
        eng = AccountingEngine()
        eng.create_double_entry("512", "101", Decimal("20000.00"), date="2025-01-05")
        eng.create_double_entry("607", "512", Decimal("3500.00"), date="2025-02-10")
        return generate_balance_sheet(eng)

    # ------------------------------------------------------------------
    def test_header_minimal(self):
        """Le HTML rendu (.flow-brand) ne contient NI TVA, NI adresse, NI SIRET,
        NI logo : nom de la société seul (le logo est dans l'en-tête PDF)."""
        html = render_bilan(self._bilan(), self.COMPANY)
        assert "N° TVA intracommunautaire" not in html
        assert "N TVA" not in html
        assert self.COMPANY["address"] not in html
        assert self.COMPANY["siret"] not in html
        assert self.COMPANY["rcs"] not in html
        assert self.COMPANY["vat_number"] not in html
        # Bloc brandé écran : nom de la société uniquement
        assert 'class="flow-brand"' in html
        assert self.LOGO not in html
        assert self.COMPANY["name"] in html

    def test_build_brand_en_tete_sans_coordonnees(self):
        """build_brand : header_chromium = logo + nom, rien d'autre."""
        from app.services.inpi_documents import build_brand
        b = build_brand(self.COMPANY)
        assert b is not None
        h = b["header_chromium"]
        for forbidden in (self.COMPANY["address"], self.COMPANY["siret"],
                          self.COMPANY["rcs"], self.COMPANY["vat_number"],
                          "Document INPI", "dépôt légal", "Inter"):
            assert forbidden not in h, f"en-tête PDF doit être minimal : {forbidden!r}"
        assert self.LOGO in h and 'height:26px' in h
        assert self.COMPANY["name"] in h

    def test_footer_unique(self):
        """AUCUNE ligne de footer in-flow dans le HTML rendu (le pied unique
        est le footerTemplate Chromium)."""
        for html in (render_bilan(self._bilan(), self.COMPANY),
                     render_compte_resultat(generate_income_statement(AccountingEngine()),
                                            self.COMPANY),
                     render_pv_ag(self._bilan(), {}, self.COMPANY),
                     render_confidentialite(self.COMPANY)):
            assert "Document INPI — dépôt légal" not in html
            assert "doc-footer" not in html

    def test_typo_aria_non_inter(self):
        """Police Arial/Helvetica (pas Inter) + letter-spacing neutralisé."""
        html = render_bilan(self._bilan(), self.COMPANY)
        # Arial en tête de la pile de polices (suivie de replis système).
        assert re.search(r"font-family:\s*Arial,\s*Helvetica", html)
        assert "Inter" not in html
        assert "letter-spacing: normal !important" in html
        assert "justify" not in html.replace("justify-content", "")

    def test_pdf_mots_intacts(self):
        """Texte extrait du PDF : aucun mot cassé (« Ca p ital », « T O TAL »,
        « char g es ») — preuve que la typo est rendue avec une vraie police."""
        from app.services.inpi_documents import html_to_pdf
        html = render_bilan(self._bilan(), self.COMPANY)
        try:
            pdf = html_to_pdf(html, brand=None)
        except RuntimeError:
            pytest.skip("Aucun moteur PDF disponible (ni weasyprint ni chromium)")
        assert pdf.startswith(b"%PDF")
        text = None
        try:
            from pypdf import PdfReader
            reader = PdfReader(io.BytesIO(pdf))
            text = "\n".join((pg.extract_text() or "") for pg in reader.pages)
        except ImportError:
            pytest.skip("pypdf indisponible — extraction texte impossible")
        assert text is not None
        compact = re.sub(r"[ \t]{2,}", " ", text)
        for broken in ("Ca p ital", "T O TAL", "char g es", "T O TAL PA SS IF"):
            assert broken not in compact, f"mot cassé détecté dans le PDF : {broken!r}"
        # Les libellés réels sont intacts (aucune lettre isolée parasite)
        # « Total actif » rendu en casse normale par les templates premium.
        assert re.search(r"TOTAL\s+ACTIF", text, re.I), "'TOTAL ACTIF' introuvable intact"
        assert "CAPITAL" in text.replace(" ", "").upper() or "BILAN" in text.upper()
