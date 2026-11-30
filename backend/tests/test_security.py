"""
Sécurité et robustesse (phase 3 du plan post-audit)
===================================================
S3.1 : écoute locale par défaut, /health sans chemin de fichier.
S3.2 : HTML du LLM filtré, logo échappé, Chromium sans JavaScript ni réseau.
"""

from __future__ import annotations

import asyncio
import re
import sys
import types
from pathlib import Path

import pytest

from app.models.database import DatabaseService
from app.services.html_sanitizer import sanitize_llm_html

MALICIOUS = [
    '<p onclick="alert(1)">Texte</p><script>alert(document.cookie)</script>',
    '<img src=x onerror="fetch(\'http://169.254.169.254/\')">Résolution',
    '<a href="javascript:alert(1)">lien</a> <iframe src="http://intranet/"></iframe>',
    '<style>body{display:none}</style><svg><script>alert(1)</script></svg>OK',
]

BACKEND = Path(__file__).resolve().parents[1]


def _fresh_db(tmp_path) -> DatabaseService:
    svc = DatabaseService.__new__(DatabaseService)
    svc._initialized = True
    svc.url = f"file:{tmp_path / 'sec.db'}"
    svc.path = tmp_path / "sec.db"
    svc.prisma = None
    svc._aiosqlite = None
    svc.mode = "uninitialized"
    return svc


# ---------------------------------------------------------------------------
# S3.1
# ---------------------------------------------------------------------------
def test_health_db_ne_revele_pas_le_chemin(tmp_path):
    async def _run():
        svc = _fresh_db(tmp_path)
        await svc.connect()
        try:
            return await svc.health()
        finally:
            await svc.disconnect()

    health = asyncio.run(_run())
    assert health["connected"] is True
    assert "path" not in health
    assert str(tmp_path) not in repr(health)


def test_ecoute_locale_par_defaut():
    """Sans API_HOST, uvicorn écoute sur 127.0.0.1 (pas sur tout le réseau)."""
    src = (BACKEND / "app" / "main.py").read_text(encoding="utf-8")
    assert 'os.getenv("API_HOST", "127.0.0.1")' in src
    assert "0.0.0.0\")" not in src


def test_env_example_local_par_defaut():
    env = (BACKEND / ".env.example").read_text(encoding="utf-8")
    assert re.search(r"^API_HOST=127\.0\.0\.1$", env, re.M)


# ---------------------------------------------------------------------------
# S3.2 — assainissement
# ---------------------------------------------------------------------------
def _assert_inoffensif(html: str) -> None:
    low = html.lower()
    for bad in ("<script", "onerror", "onclick", "javascript:", "<iframe",
                "<img", "<style", "<svg", "<a ", "href="):
        assert bad not in low, (bad, html)


@pytest.mark.parametrize("payload", MALICIOUS)
def test_sanitize_retire_scripts_et_attributs(payload):
    _assert_inoffensif(sanitize_llm_html(payload))


def test_sanitize_conserve_la_mise_en_forme_autorisee():
    src = '<p class="x">Le <strong>bilan</strong> &amp; <em>CR</em></p><ul><li>A</li></ul><br/>'
    assert sanitize_llm_html(src) == (
        "<p>Le <strong>bilan</strong> &amp; <em>CR</em></p><ul><li>A</li></ul><br>")


def test_sanitize_echappe_le_texte_et_ferme_les_balises():
    assert sanitize_llm_html("<p>1 < 2 <strong>gras") == "<p>1 &lt; 2 <strong>gras</strong></p>"


@pytest.mark.parametrize("payload", MALICIOUS)
def test_pv_ag_et_confidentialite_filtrent_le_html_injecte(payload):
    from app.services.inpi_documents import render_confidentialite, render_pv_ag

    pv = render_pv_ag({}, {}, {"name": "ACME"}, llm_resolutions={1: payload, 2: payload})
    conf = render_confidentialite({"name": "ACME"}, llm_html=payload)
    for html in (pv, conf):
        body = html.split("<body", 1)[1]
        _assert_inoffensif(body)


def test_texte_de_repli_avec_nom_de_societe_malveillant(monkeypatch):
    """Les textes de repli reprennent le nom de société sans échappement :
    ils passent aussi par le filtre."""
    from app.services.llm_document_writer import LLMDocumentWriter

    writer = LLMDocumentWriter.__new__(LLMDocumentWriter)   # sans client Ollama
    writer.model = "test"
    # write_pv_ag / write_confidentiality appellent la variante synchrone.
    monkeypatch.setattr(writer, "_generate_text_sync", lambda *a, **k: None, raising=False)
    company = {"name": '<img src=x onerror="alert(1)">ACME', "legal_form": "SAS"}
    out = writer.write_pv_ag(company, {"end_date": "2025-12-31"}, {}, {})
    conf = writer.write_confidentiality(company, {"end_date": "2025-12-31"})
    for html in [*out["resolutions"].values(), conf]:
        _assert_inoffensif(html)


@pytest.mark.parametrize("payload", MALICIOUS)
def test_sanitize_internal_liste_blanche(payload):
    """Le filtre interne de l'amont (#36/#37) délègue à la liste blanche."""
    from app.services.llm_document_writer import LLMDocumentWriter

    _assert_inoffensif(LLMDocumentWriter._sanitize_internal(payload))


# ---------------------------------------------------------------------------
# S3.4 — cache du classifieur tenant compte du sens du flux
# ---------------------------------------------------------------------------
class _NoLLM:
    """LLM factice : ne doit jamais être appelé (les règles suffisent)."""
    host, fast_model, complex_model = "http://none", "none", "none"

    def classify_transaction(self, **kw):
        return {"compte_pcg": "", "confidence": 0.0, "explication": "aucun"}


def test_cache_classifieur_distingue_le_sens_du_flux():
    from app.services.classifier import TransactionClassifier

    clf = TransactionClassifier(llm=_NoLLM())
    libelle = "VIR CLIENT ACME FACTURE 12"
    encaisse = clf.classify_one({"id": 1, "libelle": libelle, "debit": 0, "credit": 1200,
                                 "montant": 1200})
    decaisse = clf.classify_one({"id": 2, "libelle": libelle, "debit": 500, "credit": 0,
                                 "montant": -500})
    assert encaisse["compte_pcg"] == "707"
    assert decaisse["compte_pcg"] == "607"     # n'hérite plus du 707 mis en cache
    # Même sens : le cache est toujours utilisé.
    again = clf.classify_one({"id": 3, "libelle": libelle.lower(), "debit": 0,
                              "credit": 10, "montant": 10})
    assert again["compte_pcg"] == "707"
    assert len(clf._cache) == 2


def test_cache_classify_distingue_le_sens_du_flux():
    from app.services.classifier import TransactionClassifier

    clf = TransactionClassifier(llm=_NoLLM())
    assert clf.classify("VIR CLIENT FACTURE 9", 300.0)["compte_pcg"] == "707"
    assert clf.classify("VIR CLIENT FACTURE 9", -300.0)["compte_pcg"] == "607"


# ---------------------------------------------------------------------------
# S3.3 — timeout du rédacteur LLM
# ---------------------------------------------------------------------------
def test_redacteur_llm_utilise_hote_et_timeout(monkeypatch):
    import ollama

    from app.llm_client import LLMClient
    from app.services.llm_document_writer import LLMDocumentWriter

    seen: dict = {}

    class _FakeClient:
        def __init__(self, host=None, timeout=None, **kw):
            seen["host"], seen["timeout"] = host, timeout

        def chat(self, **kw):
            seen["model"] = kw.get("model")
            return {"message": {"content": "<p>Texte</p>"}}

    monkeypatch.setattr(ollama, "Client", _FakeClient)
    monkeypatch.setattr(ollama, "chat", lambda **kw: pytest.fail("appel module sans timeout"))
    monkeypatch.setenv("DOCUMENT_LLM_TIMEOUT", "42")
    llm = LLMClient(host="http://ollama.test:11434", timeout=12.5)
    writer = LLMDocumentWriter(llm_client=llm)
    assert writer._generate_text_sync("sys", "user") == "<p>Texte</p>"
    assert seen["host"] == "http://ollama.test:11434"
    # Timeout propre à la génération de documents (DOCUMENT_LLM_TIMEOUT, amont #36/#37).
    assert seen["timeout"] == writer.timeout == 42.0
    assert seen["model"] == writer.model


def test_logo_echappe_dans_l_entete_pdf():
    from app.services.inpi_documents import build_brand

    brand = build_brand({"name": "ACME",
                         "logo_data_uri": 'data:image/png;base64,AAAA" onerror="alert(1)'})
    assert 'onerror="alert(1)"' not in brand["header_chromium"]
    assert "&#34;" in brand["header_chromium"] or "&quot;" in brand["header_chromium"]


def test_chromium_sans_javascript_ni_reseau(monkeypatch):
    """Rendu PDF Chromium : contexte sans JS, requêtes réseau/fichier bloquées
    (vérifié avec un faux Playwright : Chromium n'est pas requis)."""
    from app.services import inpi_documents

    calls: dict = {}

    class _Page:
        def set_content(self, html, wait_until=None):
            calls["wait_until"] = wait_until

        def pdf(self, **kw):
            return b"%PDF-fake"

    class _Context:
        def route(self, pattern, handler):
            calls["route"] = pattern

        def new_page(self):
            return _Page()

    class _Browser:
        def new_context(self, **kw):
            calls["context_kwargs"] = kw
            return _Context()

        def new_page(self):  # ne doit plus être utilisé
            calls["browser_new_page"] = True
            return _Page()

        def close(self):
            pass

    class _PW:
        chromium = types.SimpleNamespace(launch=lambda: _Browser())

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    fake = types.ModuleType("playwright.sync_api")
    fake.sync_playwright = lambda: _PW()
    monkeypatch.setitem(sys.modules, "weasyprint", None)          # force le repli
    monkeypatch.setitem(sys.modules, "playwright", types.ModuleType("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake)

    pdf = inpi_documents.html_to_pdf("<html><body>x</body></html>")
    assert pdf == b"%PDF-fake"
    assert calls["context_kwargs"].get("java_script_enabled") is False
    pattern = calls["route"]
    for url in ("http://169.254.169.254/", "https://exemple.fr/x", "file:///C:/secret",
                "ws://intranet"):
        assert pattern.match(url), url
    assert not pattern.match("data:image/png;base64,AAAA")
    assert calls["wait_until"] == "load"
    assert "browser_new_page" not in calls
