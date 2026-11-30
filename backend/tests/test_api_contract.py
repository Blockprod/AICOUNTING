"""
Contrat frontend <-> backend de POST /api/v1/transactions/validate (étape S2.2)
==============================================================================
Le frontend attendait nb_validees / nb_rejetees / erreurs alors que le backend
renvoie entries_created / rejected : les rejets n'étaient jamais affichés.

Ce test lit l'interface TypeScript ``ValidateResponse`` du frontend et vérifie
que la réponse RÉELLE du backend contient chacune de ses clés obligatoires,
puis que les rejets du moteur sont détaillés par transaction.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import httpx
import pytest

import app.main as main
from app.services.accounting_engine import AccountingEngine

TYPES_TS = Path(__file__).resolve().parents[2] / "frontend" / "src" / "types" / "index.ts"


def _ts_required_keys(interface: str) -> set[str]:
    src = TYPES_TS.read_text(encoding="utf-8")
    m = re.search(r"export interface " + interface + r"\s*\{(.*?)\n\}", src, re.S)
    assert m, f"interface {interface} introuvable dans {TYPES_TS}"
    body = re.sub(r"/\*.*?\*/", "", m.group(1), flags=re.S)
    return {
        km.group(1)
        for line in body.splitlines()
        if (km := re.match(r"\s*([A-Za-z_]\w*)\s*:", line))  # « key?: » exclu
    }


def _post_validate(monkeypatch, payload: dict) -> httpx.Response:
    monkeypatch.setattr(main, "API_TOKEN", "")
    monkeypatch.setattr(main, "_engine", AccountingEngine())

    async def _run():
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            return await ac.post("/api/v1/transactions/validate", json=payload)

    return asyncio.run(_run())


MIXED_PAYLOAD = {"transactions": [
    {"id": 1, "date": "2025-03-01", "libelle": "CB AMAZON",
     "debit": 120.0, "credit": 0.0, "compte_pcg": "607"},
    {"id": 2, "date": "2025-03-02", "libelle": "COMPTE POLLUE",
     "debit": 10.0, "credit": 0.0, "compte_pcg": "60X7"},
    {"id": 3, "date": "2025-03-03", "libelle": "OPERATION SOLDEE",
     "debit": 50.0, "credit": 50.0, "compte_pcg": "607"},
]}


def test_ts_interface_lue():
    keys = _ts_required_keys("ValidateResponse")
    assert {"entries_created", "rejected", "errors", "persistence"} <= keys
    assert "warning" not in keys          # optionnelle (« warning?: »)


def test_reponse_validate_respecte_le_contrat_frontend(monkeypatch):
    r = _post_validate(monkeypatch, MIXED_PAYLOAD)
    assert r.status_code == 200, r.text
    body = r.json()
    missing = _ts_required_keys("ValidateResponse") - body.keys()
    assert not missing, f"clés attendues par le frontend absentes : {missing}"
    for err in body["errors"]:
        assert set(err) == set(_ts_required_keys("ValidationErrorItem"))


def test_reponse_upload_respecte_le_contrat_frontend(monkeypatch):
    monkeypatch.setattr(main, "API_TOKEN", "")
    csv = "Date;Libellé;Débit;Crédit\n01/03/2025;CB AMAZON;120,00;\n".encode("utf-8")

    async def _post():
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            return await ac.post("/api/v1/upload-csv",
                                 files={"file": ("r.csv", csv, "text/csv")})

    body = asyncio.run(_post()).json()
    missing = _ts_required_keys("UploadCSVResponse") - body.keys()
    assert not missing, f"clés attendues par le frontend absentes : {missing}"


def test_rejets_du_moteur_detailles(monkeypatch):
    body = _post_validate(monkeypatch, MIXED_PAYLOAD).json()
    assert body["entries_created"] == 1
    assert body["status"] == "partial"
    assert body["rejected"] == 2
    assert body["invalid_accounts"] == 1
    assert body["skipped"] == 1
    raisons = {e["id"]: e["raison"] for e in body["errors"]}
    assert "compte PCG invalide" in raisons[2]
    assert "soldée" in raisons[3]


def test_validation_complete_sans_rejet(monkeypatch):
    body = _post_validate(monkeypatch, {"transactions": MIXED_PAYLOAD["transactions"][:1]}).json()
    assert body["status"] == "success"
    assert body["rejected"] == 0 and body["errors"] == []


@pytest.mark.parametrize("compte,motif", [
    ("", "compte PCG manquant"),
    ("801", "classes 8 et 9"),
    ("512", "contrepartie identique au compte de banque"),
])
def test_compte_rejete_au_lieu_d_un_607_par_defaut(monkeypatch, compte, motif):
    """S2.3 : plus de compte 607 implicite ni d'écriture 512/512 ou hors bilan."""
    body = _post_validate(monkeypatch, {"transactions": [
        {"id": 1, "date": "2025-03-01", "libelle": "LIGNE", "debit": 50.0,
         "credit": 0.0, "compte_pcg": compte},
        {**MIXED_PAYLOAD["transactions"][0], "id": 2},
    ]}).json()
    assert body["entries_created"] == 1
    assert body["invalid_accounts"] == 1
    assert motif in {e["id"]: e["raison"] for e in body["errors"]}[1]
    assert all("607" not in str(e) or e["id"] != 1 for e in body["errors"])


@pytest.mark.parametrize("item", [
    {"id": 1, "date": "2025-03-01", "libelle": "A", "debit": 10.0, "credit": 0.0,
     "compte_pcg": "607", "validated": False},
])
def test_ligne_non_validee_signalee(monkeypatch, item):
    body = _post_validate(monkeypatch, {
        "transactions": [item, {**MIXED_PAYLOAD["transactions"][0], "id": 2}],
    }).json()
    assert body["entries_created"] == 1
    assert {"id": 1, "raison": "non validée par l'utilisateur"} in body["errors"]
