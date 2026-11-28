"""
AICOUNTING - Backend FastAPI
============================
Point d'entrée de l'API de comptabilité automatisée (PCG français).

Phase 1 :
    - Upload & parsing de fichiers CSV bancaires
    - Classification intelligente des libellés vers le Plan Comptable Général

Endpoints :
    GET  /health                 -> état du service + connectivité Ollama
    POST /api/v1/upload-csv      -> parse un CSV bancaire et renvoie les transactions normalisées
    POST /api/v1/classify        -> parse + classify les transactions via le LLM local

Exécution :
    uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
"""

from __future__ import annotations

import csv
import io
import logging
import os
import re
import unicodedata
from pathlib import Path
from typing import Any, Optional

import pandas as pd
from dotenv import load_dotenv
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

# ---------------------------------------------------------------------------
# Configuration .env (backend/.env puis racine projet)
# ---------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent.parent          # .../backend
for env_candidate in (BASE_DIR / ".env", BASE_DIR.parent / ".env"):
    if env_candidate.exists():
        load_dotenv(env_candidate)

# ---------------------------------------------------------------------------
# Logging structuré et détaillé (debugging)
# ---------------------------------------------------------------------------
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
logging.basicConfig(
    level=getattr(logging, LOG_LEVEL, logging.INFO),
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("aiccounting.api")

# ---------------------------------------------------------------------------
# Imports internes (après chargement du .env pour la config)
# ---------------------------------------------------------------------------
from app.services.classifier import TransactionClassifier  # noqa: E402

# ---------------------------------------------------------------------------
# Application FastAPI
# ---------------------------------------------------------------------------
app = FastAPI(
    title="AICOUNTING API",
    description=(
        "Comptabilité automatisée pour société française — classification "
        "des libellés bancaires vers le Plan Comptable Général (PCG) via LLM local (Ollama)."
    ),
    version="1.0.0",
    docs_url="/docs",
    redoc_url="/redoc",
)

# CORS (frontend Next.js)
ALLOWED_ORIGINS = [
    o.strip()
    for o in os.getenv(
        "CORS_ALLOWED_ORIGINS",
        "http://localhost:3000,http://127.0.0.1:3000",
    ).split(",")
    if o.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Classifier singleton (initialisé paresseusement)
_classifier: Optional[TransactionClassifier] = None


def get_classifier() -> TransactionClassifier:
    """Retourne (et crée si besoin) le singleton de classification."""
    global _classifier
    if _classifier is None:
        logger.info("Initialisation du TransactionClassifier (LLM local Ollama)…")
        _classifier = TransactionClassifier()
    return _classifier


# ---------------------------------------------------------------------------
# Normalisation / Parsing CSV
# ---------------------------------------------------------------------------
# Mapping des variantes de noms de colonnes (banques françaises : BNP, SG,
# Qonto, Revolut, Fortuneo…) vers nos 4 champs canoniques.
COLUMN_ALIASES: dict[str, list[str]] = {
    "date": ["date", "datedevaleur", "datedecomptabilite", "data", "fechasaldo"],
    "libelle": ["libelle", "description", "concept", "remise", "reference", "memo"],
    "debit": ["debit", "montantde", "paiement", "sortie", "withdrawal"],
    "credit": ["credit", "montantpour", "encaissement", "entree", "deposit"],
}

# Accents -> ASCII + suppression ponctuation pour comparer les en-têtes
def _normalize_header(name: str) -> str:
    name = unicodedata.normalize("NFKD", str(name))
    name = name.encode("ascii", "ignore").decode("ascii").lower()
    return re.sub(r"[^a-z0-9]", "", name)


def _parse_amount(value: Any) -> float:
    """Convertit un montant 'français' ("1 234,56", "-1.234,56 €", "(12,30)") en float."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip()
    if not s or s.lower() in ("nan", "none", "-"):
        return 0.0
    s = unicodedata.normalize("NFKD", s).replace("€", "").replace("EUR", "", 1)
    s = re.sub(r"[^\d,.\-()]", "", s)          # garde chiffres , . - ( )
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()").replace(" ", "")
    # Format FR : dernière virgule = séparateur décimal
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    try:
        amount = float(s) if s else 0.0
    except ValueError:
        logger.warning("Montant non parsé : %r -> 0.0", value)
        return 0.0
    return -amount if neg else amount


def _parse_dates(series: pd.Series) -> pd.Series:
    """Parses dates FR (JJ/MM/AAAA, JJ-MM-AAAA) puis ISO (AAAA-MM-JJ)."""
    parsed = pd.to_datetime(series, dayfirst=True, errors="coerce", utc=True)
    if parsed.isna().all():
        parsed = pd.to_datetime(series, dayfirst=False, errors="coerce", utc=True)
    return parsed


def parse_bank_csv(content: bytes, filename: str = "<memory>") -> list[dict]:
    """
    Parse un contenu CSV bancaire (UTF-8 / Latin-1, délimiteur auto-détecté)
    et retourne une liste de transactions normalisées :
        {id, date, libelle, debit, credit, montant}
    Lève ValueError si le format est invalide/incomplet.
    """
    # --- Encodage : UTF-8 (avec/sans BOM) puis fallback Latin-1 ------------
    text: Optional[str] = None
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            text = content.decode(encoding)
            logger.debug("CSV décodé avec l'encodage %s (%s)", encoding, filename)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise ValueError("Impossible de décoder le fichier (UTF-8 / Latin-1 testés).")

    # --- Détection du délimiteur -------------------------------------------
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t;")  # type: ignore[name-defined]
        delimiter = dialect.delimiter
    except Exception:
        delimiter = ";" if text.count(";") > text.count(",") else ","
    logger.debug("Délimiteur détecté : %r", delimiter)

    try:
        df = pd.read_csv(io.StringIO(text), sep=delimiter, dtype=str, engine="python")
    except Exception as exc:
        raise ValueError(f"CSV illisible par pandas : {exc}") from exc

    if df.empty:
        raise ValueError("Le fichier CSV est vide.")

    # --- Mapping des colonnes ------------------------------------------------
    normalized_map = {_normalize_header(c): c for c in df.columns}
    rename: dict[str, str] = {}
    missing: list[str] = []
    for canonical, aliases in COLUMN_ALIASES.items():
        found = next((normalized_map[a] for a in aliases if a in normalized_map), None)
        if found is None:
            missing.append(canonical.capitalize())
        else:
            rename[found] = canonical
    if missing:
        raise ValueError(
            f"Colonnes manquantes : {', '.join(missing)}. "
            f"Colonnes attendues (variantes acceptées) : Date, Libellé, Débit, Crédit. "
            f"Colonnes trouvées : {list(df.columns)}"
        )
    df = df.rename(columns=rename)
    logger.info("Colonnes mappées : %s", rename)

    # --- Nettoyage / normalisation -------------------------------------------
    df["date"] = _parse_dates(df["date"])
    bad_dates = int(df["date"].isna().sum())
    if bad_dates == len(df):
        raise ValueError("Aucune date valide détectée dans la colonne 'Date'.")
    if bad_dates:
        logger.warning("%d ligne(s) avec date invalide -> supprimées", bad_dates)
        df = df.dropna(subset=["date"])

    df["libelle"] = df["libelle"].fillna("").astype(str).str.strip()
    empty_lib = int((df["libelle"] == "").sum())
    if empty_lib:
        logger.warning("%d ligne(s) sans libellé conservée(s) (marquées vides)", empty_lib)

    df["debit"] = df["debit"].map(_parse_amount).abs()
    df["credit"] = df["credit"].map(_parse_amount).abs()

    # Si une banque remplit les deux colonnes négatives ou une seule colonne montant
    both_zero = (df["debit"] == 0) & (df["credit"] == 0)
    if both_zero.any():
        logger.warning("%d ligne(s) avec débit=crédit=0 conservée(s)", int(both_zero.sum()))

    df = df.sort_values("date").reset_index(drop=True)

    transactions: list[dict] = []
    for idx, row in df.iterrows():
        montant = float(row["credit"] - row["debit"])
        transactions.append(
            {
                "id": int(idx) + 1,
                "date": row["date"].strftime("%Y-%m-%d"),
                "libelle": str(row["libelle"]),
                "debit": round(float(row["debit"]), 2),
                "credit": round(float(row["credit"]), 2),
                "montant": round(montant, 2),
            }
        )
    logger.info("CSV '%s' : %d transaction(s) normalisée(s)", filename, len(transactions))
    return transactions


# ---------------------------------------------------------------------------
# Modèles Pydantic (schémas de réponse / requêtes)
# ---------------------------------------------------------------------------
class Transaction(BaseModel):
    id: int
    date: str
    libelle: str
    debit: float
    credit: float
    montant: float


class UploadCSVResponse(BaseModel):
    status: str = "success"
    filename: str
    nb_transactions: int
    total_debit: float
    total_credit: float
    solde: float
    transactions: list[Transaction]


class ClassifyRequest(BaseModel):
    transactions: list[Transaction] = Field(..., min_length=1)


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------
@app.get("/", tags=["meta"])
async def root() -> dict:
    return {
        "app": "AICOUNTING API",
        "version": app.version,
        "docs": "/docs",
        "endpoints": ["/health", "/api/v1/upload-csv", "/api/v1/classify"],
    }


@app.get("/health", tags=["meta"])
async def health() -> JSONResponse:
    """État du service + vérification de la connectivité Ollama."""
    classifier = get_classifier()
    ollama_ok = classifier.llm.health_check()
    payload = {
        "status": "ok" if ollama_ok else "degraded",
        "ollama_reachable": ollama_ok,
        "models": {"fast": classifier.llm.fast_model, "complex": classifier.llm.complex_model},
    }
    return JSONResponse(status_code=200 if ollama_ok else 503, content=payload)


@app.post(
    "/api/v1/upload-csv",
    response_model=UploadCSVResponse,
    response_model_exclude_none=True,
    tags=["csv"],
    summary="Uploader et parser un CSV bancaire",
)
async def upload_csv(file: UploadFile = File(...)) -> UploadCSVResponse:
    """
    Accepte un fichier CSV bancaire (colonnes : Date, Libellé, Débit, Crédit).
    - Détection automatique encodage (UTF-8/Latin-1) et délimiteur (`,`/`;`)
    - Support des montants au format français (« 1 234,56 »)
    - Renvoie les transactions normalisées + totaux.
    """
    if not file.filename or not file.filename.lower().endswith((".csv", ".txt")):
        raise HTTPException(
            status_code=400,
            detail=f"Type de fichier non supporté : '{file.filename}'. Fournir un fichier .csv",
        )

    max_bytes = int(os.getenv("MAX_UPLOAD_SIZE_MB", "10")) * 1024 * 1024
    content = await file.read()
    if len(content) > max_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"Fichier trop volumineux ({len(content) // 1024 // 1024} Mo, max {max_bytes // 1024 // 1024} Mo).",
        )
    if not content.strip():
        raise HTTPException(status_code=400, detail="Le fichier est vide.")

    logger.info("Upload reçu : '%s' (%d octets)", file.filename, len(content))
    try:
        transactions = parse_bank_csv(content, file.filename)
    except ValueError as exc:
        logger.error("Échec du parsing CSV '%s' : %s", file.filename, exc)
        raise HTTPException(status_code=422, detail=str(exc))
    except Exception as exc:  # pragma: no cover — filet de sécurité
        logger.exception("Erreur inattendue lors du parsing de '%s'", file.filename)
        raise HTTPException(status_code=500, detail=f"Erreur interne de parsing : {exc}")

    if not transactions:
        raise HTTPException(status_code=422, detail="Aucune transaction exploitable trouvée dans le CSV.")

    return UploadCSVResponse(
        filename=file.filename,
        nb_transactions=len(transactions),
        total_debit=round(sum(t["debit"] for t in transactions), 2),
        total_credit=round(sum(t["credit"] for t in transactions), 2),
        solde=round(sum(t["montant"] for t in transactions), 2),
        transactions=[Transaction(**t) for t in transactions],
    )


@app.post(
    "/api/v1/classify",
    tags=["classification"],
    summary="Classifie des transactions vers le PCG via le LLM local",
)
async def classify(request: ClassifyRequest) -> JSONResponse:
    """
    Prend une liste de transactions (issue de /upload-csv) et renvoie pour
    chacune : compte_pcg, libelle_compte, confidence, explication, statut
    ('auto_validated' si confiance >= seuil, sinon 'needs_review').
    """
    classifier = get_classifier()
    try:
        results = classifier.classify_transactions([t.model_dump() for t in request.transactions])
    except Exception as exc:
        logger.exception("Échec de la classification")
        raise HTTPException(status_code=500, detail=f"Erreur de classification : {exc}")

    summary = {
        "total": len(results),
        "auto_validated": sum(1 for r in results if r["statut"] == "auto_validated"),
        "needs_review": sum(1 for r in results if r["statut"] == "needs_review"),
    }
    logger.info("Classification terminée : %s", summary)
    return JSONResponse({"status": "success", "summary": summary, "results": results})


# ---------------------------------------------------------------------------
# Gestion globale des erreurs non capturées
# ---------------------------------------------------------------------------
@app.exception_handler(Exception)
async def unhandled_exception_handler(request, exc: Exception) -> JSONResponse:  # noqa: ANN001
    logger.exception("Erreur non gérée sur %s %s", request.method, request.url.path)
    return JSONResponse(status_code=500, content={"status": "error", "detail": "Erreur interne du serveur."})


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "app.main:app",
        host=os.getenv("API_HOST", "0.0.0.0"),
        port=int(os.getenv("API_PORT", "8000")),
        reload=os.getenv("API_RELOAD", "false").lower() in ("1", "true", "yes"),
    )
