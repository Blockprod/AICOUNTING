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

Attendu : 3 écritures et un solde banque de 420,00. Le test de duplication
est en xfail strict jusqu'à la correction S2.1.

Constat découvert en écrivant ce test : upsert_company() fait
float(data["capital"]). Un capital vide (valeur par défaut du frontend) ou
formaté « 1 000.00 » (valeur par défaut de CompanyInfo et exemple affiché par
le frontend) lève ValueError : la société n'est jamais enregistrée et AUCUNE
écriture n'est persistée (« memory_only »). Le scénario de duplication utilise
donc un capital numérique ; le bug du capital a son propre test xfail.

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


def _run_scenario(tmp_path, monkeypatch, company: dict | None = None) -> dict:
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

                r = await ac.post("/api/v1/transactions/validate", json={"transactions": [
                    _tx(1, "2025-04-01", "PRLV EDF", 60, 0, "6061"),
                ]})
                assert r.status_code == 200, r.text

                await _restart()
                out["entries_after_restart_2"] = len(main._engine.entries)
                out["numeros"] = [e.numero for e in main._engine.entries]
                out["solde_512"] = main._engine.account_balances().get("512")
        finally:
            await svc.disconnect()
        return out

    return asyncio.run(_scenario())


def _require_first_restart_ok(out: dict) -> None:
    """Préconditions du scénario : échec franc (pas d'AssertionError)."""
    if out["persistence_1"] != "persisted" or out["entries_after_restart_1"] != 2:
        pytest.fail(f"précondition non remplie (persistance du 1er lot) : {out}")


def test_premier_redemarrage_rehydrate_le_journal(tmp_path, monkeypatch):
    """Précondition (déjà vraie avec un capital numérique)."""
    out = _run_scenario(tmp_path, monkeypatch)
    assert out["persistence_1"] == "persisted"
    assert out["entries_after_restart_1"] == 2


@pytest.mark.xfail(strict=True, raises=AssertionError,
                   reason="S2.1 — journal réenregistré sous une 2e société puis chargé deux fois")
def test_pas_de_duplication_apres_second_redemarrage(tmp_path, monkeypatch):
    out = _run_scenario(tmp_path, monkeypatch)
    _require_first_restart_ok(out)
    assert out["entries_after_restart_2"] == 3, out
    assert out["solde_512"] == Decimal("420.00"), out


@pytest.mark.parametrize("capital", [
    pytest.param("", id="capital-vide-defaut-frontend"),
    pytest.param("1 000.00", id="capital-defaut-CompanyInfo"),
])
@pytest.mark.xfail(strict=True, raises=AssertionError,
                   reason="nouveau constat — float(capital) lève ValueError dans upsert_company")
def test_persistance_avec_capital_non_numerique(tmp_path, monkeypatch, capital):
    out = _run_scenario(tmp_path, monkeypatch, {"name": "ACME", "capital": capital})
    assert out["persistence_1"] == "persisted", out
    assert out["entries_after_restart_1"] == 2, out
