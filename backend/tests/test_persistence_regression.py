"""
Régression : duplication du journal après redémarrage (étape S0.5 du plan)
==========================================================================
Scénario de l'audit, rejoué à travers les routes FastAPI avec le vrai
aiosqlite sur une base temporaire :

    1. l'utilisateur enregistre sa société « ACME » puis valide 2 transactions ;
    2. redémarrage : _company_info est vidé, le moteur est réhydraté ;
    3. il valide 1 transaction : main.py retombe sur {"name": "MA SOCIETE"},
       crée une 2e société et réenregistre TOUT le journal sous celle-ci ;
    4. redémarrage : load_entries() charge les écritures des deux sociétés.

Attendu : 3 écritures et un solde banque de 420,00 (corrigé en S2.1 :
société active restaurée au démarrage, journal filtré par société,
modèle mono-société — décision D13).

Constat découvert en écrivant ce test (corrigé en S2.0) : upsert_company()
faisait float(data["capital"]). Un capital vide (valeur par défaut du
frontend) ou formaté « 1 000.00 » (valeur par défaut de CompanyInfo) levait
ValueError : la société n'était jamais enregistrée et AUCUNE écriture n'était
persistée (« memory_only »). Voir test_persistance_avec_capital_formate.

Les préconditions d'un test xfail échouent via pytest.fail() (et non assert) :
avec raises=AssertionError, une précondition fausse fait ÉCHOUER le test au lieu
d'être masquée en xfail.
"""

from __future__ import annotations

import asyncio
from decimal import Decimal

import httpx
import pytest

import app.main as main
from app.models.database import DatabaseService
from app.services.accounting_engine import AccountingEngine


def _fresh_db(tmp_path) -> DatabaseService:
    """DatabaseService pointée sur une base temporaire (contourne le singleton)."""
    svc = DatabaseService.__new__(DatabaseService)
    svc._initialized = True
    svc.url = f"file:{tmp_path / 'regression.db'}"
    svc.path = tmp_path / "regression.db"
    svc.prisma = None
    svc._aiosqlite = None
    svc.mode = "uninitialized"
    return svc


def _tx(id_, date, libelle, debit, credit, compte):
    return {"id": id_, "date": date, "libelle": libelle,
            "debit": debit, "credit": credit, "compte_pcg": compte}


def _run_scenario(tmp_path, monkeypatch, company: dict | None = None,
                  rename_to: str | None = None) -> dict:
    company = company or {"name": "ACME", "capital": "1000"}
    svc = _fresh_db(tmp_path)

    async def _init_db():
        await svc.connect()
        return svc

    monkeypatch.setattr(main, "get_db", lambda: svc)
    monkeypatch.setattr(main, "init_db", _init_db)
    monkeypatch.setattr(main, "API_TOKEN", "")
    monkeypatch.setattr(main, "_engine", AccountingEngine())
    monkeypatch.setattr(main, "_company_info", {})

    async def _restart():
        """Simule un redémarrage du processus : état mémoire perdu."""
        monkeypatch.setattr(main, "_engine", AccountingEngine())
        monkeypatch.setattr(main, "_company_info", {})
        await main._startup()

    async def _scenario() -> dict:
        out: dict = {}
        transport = httpx.ASGITransport(app=main.app)
        try:
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
                await main._startup()
                r = await ac.post("/api/v1/documents/company", json=company)
                assert r.status_code == 200, r.text

                r = await ac.post("/api/v1/transactions/validate", json={"transactions": [
                    _tx(1, "2025-03-01", "CB AMAZON", 120, 0, "607"),
                    _tx(2, "2025-03-02", "VIR CLIENT", 0, 600, "706"),
                ]})
                assert r.status_code == 200, r.text
                out["persistence_1"] = r.json()["persistence"]

                await _restart()
                out["entries_after_restart_1"] = len(main._engine.entries)

                if rename_to:
                    r = await ac.post("/api/v1/documents/company",
                                      json={**company, "name": rename_to})
                    assert r.status_code == 200, r.text

                r = await ac.post("/api/v1/transactions/validate", json={"transactions": [
                    _tx(1, "2025-04-01", "PRLV EDF", 60, 0, "6061"),
                ]})
                assert r.status_code == 200, r.text

                await _restart()
                out["entries_after_restart_2"] = len(main._engine.entries)
                out["numeros"] = [e.numero for e in main._engine.entries]
                out["solde_512"] = main._engine.account_balances().get("512")
                out["company_after_restart"] = dict(main._company_info)
                out["nb_companies"] = await svc.count_companies()
        finally:
            await svc.disconnect()
        return out

    return asyncio.run(_scenario())


def test_lifespan_ouvre_et_ferme_la_base(monkeypatch):
    """S4.2 : le cycle de vie FastAPI (lifespan) appelle _startup et _shutdown."""
    from fastapi.testclient import TestClient

    calls: list[str] = []

    async def _start():
        calls.append("startup")

    async def _stop():
        calls.append("shutdown")

    monkeypatch.setattr(main, "_startup", _start)
    monkeypatch.setattr(main, "_shutdown", _stop)
    with TestClient(main.app):
        assert calls == ["startup"]
    assert calls == ["startup", "shutdown"]


def _require_first_restart_ok(out: dict) -> None:
    """Préconditions du scénario : échec franc (pas d'AssertionError)."""
    if out["persistence_1"] != "persisted" or out["entries_after_restart_1"] != 2:
        pytest.fail(f"précondition non remplie (persistance du 1er lot) : {out}")


def test_premier_redemarrage_rehydrate_le_journal(tmp_path, monkeypatch):
    """Précondition (déjà vraie avec un capital numérique)."""
    out = _run_scenario(tmp_path, monkeypatch)
    assert out["persistence_1"] == "persisted"
    assert out["entries_after_restart_1"] == 2


def test_pas_de_duplication_apres_second_redemarrage(tmp_path, monkeypatch):
    """S2.1 : la société active est restaurée au démarrage ; le journal n'est
    plus réenregistré sous une 2e société ni chargé deux fois."""
    out = _run_scenario(tmp_path, monkeypatch)
    _require_first_restart_ok(out)
    assert out["entries_after_restart_2"] == 3, out
    assert out["numeros"] == [1, 2, 3], out
    assert out["solde_512"] == Decimal("420.00"), out
    assert out["company_after_restart"]["name"] == "ACME", out
    assert out["nb_companies"] == 1, out


def test_renommer_la_societe_ne_cree_pas_de_doublon(tmp_path, monkeypatch):
    """Renommer la société met à jour la société active (mono-société, D13)."""
    out = _run_scenario(tmp_path, monkeypatch, rename_to="ACME RENOMMÉE")
    _require_first_restart_ok(out)
    assert out["nb_companies"] == 1, out
    assert out["company_after_restart"]["name"] == "ACME RENOMMÉE", out
    assert out["entries_after_restart_2"] == 3, out


@pytest.mark.parametrize("capital", [
    pytest.param("", id="capital-vide-defaut-frontend"),
    pytest.param("1 000.00", id="capital-defaut-CompanyInfo"),
    pytest.param("1 000,00", id="capital-virgule"),
    pytest.param("10 000 €", id="capital-espace-fine-euro"),
])
def test_persistance_avec_capital_formate(tmp_path, monkeypatch, capital):
    """S2.0 : un capital vide ou formaté ne doit plus bloquer la persistance."""
    out = _run_scenario(tmp_path, monkeypatch, {"name": "ACME", "capital": capital})
    assert out["persistence_1"] == "persisted", out
    assert out["entries_after_restart_1"] == 2, out


@pytest.mark.parametrize("raw,expected", [
    ("", "0"), (None, "0"), ("1000", "1000"), ("1 000.00", "1000.00"),
    ("1 000,00", "1000.00"), ("1.000,50", "1000.50"), ("1,000.50", "1000.50"),
    ("10 000 €", "10000"), (2500, "2500"),
])
def test_parse_capital(raw, expected):
    from app.models.database import parse_capital
    assert parse_capital(raw) == Decimal(expected)


@pytest.mark.parametrize("raw", ["mille", "12abc", "-100"])
def test_parse_capital_refuse_les_valeurs_invalides(raw):
    from app.models.database import parse_capital
    with pytest.raises(ValueError):
        parse_capital(raw)


def test_api_refuse_un_capital_non_numerique(monkeypatch):
    """Refus explicite (422) plutôt qu'un échec silencieux de persistance."""
    monkeypatch.setattr(main, "API_TOKEN", "")

    async def _post():
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            return await ac.post("/api/v1/documents/company",
                                 json={"name": "ACME", "capital": "mille euros"})

    r = asyncio.run(_post())
    assert r.status_code == 422
    assert "Capital social invalide" in r.text
