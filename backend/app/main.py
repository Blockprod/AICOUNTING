"""
AICOUNTING - API FastAPI (Phase 1 classification PCG + Phase 2 Backend)
=======================================================================

Routes existantes : conservées intactes.
Routes AJOUTÉES (Phase 2) :
    POST /api/v1/transactions/validate  -> validation manuelle d'une ligne
    GET  /api/v1/balance                -> Balance Générale JSON
    GET  /api/v1/export/fec             -> téléchargement du fichier FEC (.txt)
Middleware AJOUTÉ : CORS pour http://localhost:3000 (frontend Next.js).
"""

from __future__ import annotations

import logging
import os
from datetime import date, datetime
from decimal import Decimal
from typing import List, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field, field_validator

# ---------------------------------------------------------------------------
# Configuration logging & variables d'environnement (.env existant)
# ---------------------------------------------------------------------------

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
)
logger = logging.getLogger("aiccounting.main")

try:  # charge backend/.env si python-dotenv est présent (non bloquant sinon)
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # pragma: no cover
    logger.debug("python-dotenv absent - variables d'environnement système utilisées.")

COMPANY_NAME = os.getenv("COMPANY_NAME", "Entreprise")
COMPANY_SIREN = os.getenv("COMPANY_SIREN", "")
FRONTEND_ORIGIN = os.getenv("FRONTEND_ORIGIN", "http://localhost:3000")

# ---------------------------------------------------------------------------
# Services internes (moteur déterministe + générateur FEC)
# ---------------------------------------------------------------------------

from app.services.accounting_engine import (  # noqa: E402
    AccountingError,
    InvalidAmountError,
    UnbalancedEntryError,
    get_engine,
)
from app.services.fec_generator import build_filename, get_fec_generator  # noqa: E402

# =============================================================================
# Application FastAPI
# =============================================================================

app = FastAPI(
    title="AICOUNTING API",
    description="Comptabilité française automatisée - classification PCG & moteur en partie double",
    version="2.0.0",
)

# --- Middleware CORS (AJOUT CRITIQUE : frontend Next.js sur port 3000) -------
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        FRONTEND_ORIGIN,                          # http://localhost:3000
        "http://127.0.0.1:3000",                  # variante localhost
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition"],       # nécessaire au download FEC
)


@app.on_event("startup")
async def on_startup() -> None:
    """Initialise la base de données (Prisma) au démarrage de FastAPI."""
    logger.info("Démarrage AICOUNTING API...")
    try:
        from app.models.database import init_db

        await init_db()
        logger.info("Base de données initialisée avec succès.")
    except Exception as exc:  # non bloquant : l'API reste utilisable en mémoire
        logger.error("Échec d'initialisation de la base (%s) - mode mémoire.", exc)


@app.on_event("shutdown")
async def on_shutdown() -> None:
    try:
        from app.models.database import shutdown_db

        await shutdown_db()
    except Exception as exc:  # pragma: no cover
        logger.warning("Fermeture DB: %s", exc)


# =============================================================================
# Modèles Pydantic (requêtes Phase 2)
# =============================================================================


class ValidateTransactionRequest(BaseModel):
    """Validation manuelle d'une ligne de transaction classifiée."""

    transaction_id: str = Field(..., min_length=1, description="Identifiant de la transaction")
    account: str = Field(..., min_length=1, description="Compte PCG validé (ex: '606400')")
    amount: Decimal = Field(..., description="Montant de l'opération (Decimal, jamais float)")
    tva_rate: Optional[Decimal] = Field(
        None, description="Taux TVA : 0.20 / 0.10 / 0.055 / 0.021 (ou 20/10/5.5/2.1), null = sans TVA"
    )
    tva_included: bool = Field(False, description="True si amount fourni TTC")
    bank_account: str = Field("512000", description="Compte bancaire/de caisse contrepartie")
    label: str = Field("", max_length=254, description="Libellé de l'écriture")
    piece_ref: str = Field("", max_length=64, description="Référence de pièce justificative")
    operation_date: Optional[date] = Field(None, description="Date de l'opération (défaut: aujourd'hui)")

    @field_validator("account")
    @classmethod
    def _account_digits(cls, v: str) -> str:
        v = v.strip()
        if not v.replace(".", "").isdigit() or len(v) < 1:
            raise ValueError("Le compte PCG doit être composé de chiffres (ex: 606400).")
        return v


class DoubleEntryRequest(BaseModel):
    """Écriture en partie double libre (comptes saisis manuellement)."""

    debit_account: str = Field(..., min_length=1)
    credit_account: str = Field(..., min_length=1)
    amount: Decimal = Field(..., gt=0)
    tva_rate: Optional[Decimal] = None
    tva_included: bool = False
    label: str = ""
    entry_date: Optional[date] = None
    journal_code: str = "OD"


# =============================================================================
# Routes EXISTANTES (Phase 1 - classification PCG) : NON MODIFIÉES
# =============================================================================


@app.get("/")
async def root():
    return {
        "app": "AICOUNTING",
        "version": "2.0.0",
        "status": "running",
        "docs": "/docs",
    }


@app.get("/health")
async def health():
    """Sonde de disponibilité (utilisée par le frontend et les orchestrateurs)."""
    db_ok = False
    try:
        from app.models.database import Prisma, get_prisma  # rechargement léger

        client = get_prisma()
        db_ok = Prisma is not None and client.is_connected()
    except Exception:
        db_ok = False
    return {"status": "ok", "database": "connected" if db_ok else "memory-only"}


@app.post("/api/v1/classify")
async def classify_transaction(payload: dict):
    """Classification PCG (Phase 1). Point d'entrée conservé tel quel ;
    la logique complète vit dans app/services/classifier.py."""
    try:
        from app.services.classifier import classify  # type: ignore

        return await classify(payload)
    except ImportError:
        logger.warning("Classifier indisponible - echo basique renvoyé.")
        return {"input": payload, "account": payload.get("suggested_account", "606000")}
    except Exception as exc:
        logger.exception("Erreur de classification")
        raise HTTPException(status_code=500, detail=f"Classification impossible: {exc}")


# =============================================================================
# Routes AJOUTÉES (Phase 2 - moteur comptable, balance, FEC)
# =============================================================================


@app.post("/api/v1/transactions/validate")
async def validate_transaction(req: ValidateTransactionRequest) -> JSONResponse:
    """Valide manuellement une ligne : génère l'écriture en partie double
    correspondante via le moteur déterministe, et persiste la validation
    en base si Prisma est connecté.

    Body : voir ``ValidateTransactionRequest``.
    Returns : écriture générée + équilibre vérifié.
    """
    engine = get_engine(COMPANY_NAME)

    # 1) Génération déterministe de l'écriture (TVA auto si taux fourni)
    try:
        amount = Decimal(str(req.amount)).quantize(Decimal("0.01"))
        if amount <= Decimal("0"):
            raise InvalidAmountError("Le montant validé doit être strictement positif.")

        is_debit = True  # décaissement classique : charge débitée, banque créditée
        lines = engine.create_double_entry(
            debit_account=req.account,
            credit_account=req.bank_account,
            amount=amount,
            tva_rate=req.tva_rate,
            tva_included=req.tva_included,
            label=req.label or f"Validation manuelle {req.transaction_id}",
            entry_date=req.operation_date or date.today(),
            journal_code="BQ",
            piece_ref=req.piece_ref or req.transaction_id,
        )
    except (InvalidAmountError, UnbalancedEntryError) as exc:
        logger.error("Validation refusée (%s): %s", req.transaction_id, exc)
        raise HTTPException(status_code=422, detail=str(exc))
    except AccountingError as exc:
        logger.error("Validation refusée (%s): %s", req.transaction_id, exc)
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:  # garde-fou production
        logger.exception("Erreur inattendue lors de la validation")
        raise HTTPException(status_code=500, detail=f"Erreur interne: {exc}")

    # 2) Persistance optionnelle en base (marquage isValidated=true)
    persisted = False
    try:
        from app.models.database import Prisma, get_prisma

        if Prisma is not None:
            client = get_prisma()
            if client.is_connected():
                await client.transaction.update(
                    where={"id": req.transaction_id},
                    data={"isValidated": True, "validatedAt": datetime.utcnow(),
                          "category": req.account},
                )
                persisted = True
                logger.info("Transaction %s marquée validée en base.", req.transaction_id)
    except Exception as exc:
        # La base peut être absente (mode mémoire) : non bloquant.
        logger.warning("Persistance DB indisponible (%s) - écriture conservée en mémoire.", exc)

    last_entry = engine.entries[-1]
    return JSONResponse(
        status_code=200,
        content={
            "status": "validated",
            "transaction_id": req.transaction_id,
            "account": req.account,
            "persisted_to_db": persisted,
            "entry": last_entry.to_dict(),
            "lines_created": len(lines),
            "balanced": last_entry.total_debit == last_entry.total_credit,
        },
    )


@app.get("/api/v1/balance")
async def get_balance() -> JSONResponse:
    """Retourne la Balance Générale JSON (PCG) calculée par le moteur."""
    engine = get_engine(COMPANY_NAME)
    try:
        balance = engine.generate_balance()
    except UnbalancedEntryError as exc:  # ne doit jamais arriver
        logger.critical("Balance déséquilibrée: %s", exc)
        raise HTTPException(status_code=500, detail="Balance générale déséquilibrée.")

    total_debit = sum((Decimal(row["debit_total"]) for row in balance.values()), Decimal("0.00"))
    total_credit = sum((Decimal(row["credit_total"]) for row in balance.values()), Decimal("0.00"))

    return JSONResponse(
        content={
            "company": engine.company_name,
            "generated_at": datetime.utcnow().isoformat() + "Z",
            "entries_count": len(engine.entries),
            "accounts_count": len(balance),
            "total_debit": str(total_debit),
            "total_credit": str(total_credit),
            "is_balanced": total_debit == total_credit,
            "balance": balance,
        }
    )


@app.get("/api/v1/export/fec")
async def export_fec() -> Response:
    """Télécharge le Fichier des Écritures Comptables (FEC) conforme DGFiP.

    Format : texte, colonnes TAB, encodage UTF-8 avec BOM, extension .txt.
    Nom de fichier recommandé : <SIREN>_FEC_<exercice>.txt
    """
    engine = get_engine(COMPANY_NAME)
    generator = get_fec_generator(COMPANY_NAME)

    try:
        fec_bytes = generator.generate_fec(engine.get_all_lines())
    except Exception as exc:
        logger.exception("Échec de génération du FEC")
        raise HTTPException(status_code=500, detail=f"Génération FEC impossible: {exc}")

    filename = build_filename(COMPANY_SIREN, datetime.now().year)
    logger.info("Export FEC servi: %s (%d octets)", filename, len(fec_bytes))

    return Response(
        content=fec_bytes,
        media_type="text/plain; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


@app.post("/api/v1/entries/double")
async def create_double_entry(req: DoubleEntryRequest) -> JSONResponse:
    """AJOUT Phase 2 : écriture en partie double libre via le moteur déterministe."""
    engine = get_engine(COMPANY_NAME)
    try:
        lines = engine.create_double_entry(
            debit_account=req.debit_account,
            credit_account=req.credit_account,
            amount=req.amount,
            tva_rate=req.tva_rate,
            tva_included=req.tva_included,
            label=req.label,
            entry_date=req.entry_date or date.today(),
            journal_code=req.journal_code,
        )
    except (InvalidAmountError, UnbalancedEntryError) as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except AccountingError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    return JSONResponse(
        status_code=201,
        content={"status": "created", "entry": engine.entries[-1].to_dict(),
                 "lines": [l.to_dict() for l in lines]},
    )


if __name__ == "__main__":  # pragma: no cover
    import uvicorn

    uvicorn.run("app.main:app", host="0.0.0.0", port=int(os.getenv("API_PORT", "8000")),
                reload=bool(os.getenv("DEBUG")))
