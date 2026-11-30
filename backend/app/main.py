"""
AICOUNTING - Backend FastAPI (point d'entrée complet)
=====================================================
API de comptabilité automatisée pour société française (PCG).

Endpoints :
    GET  /health                          -> état du service + Ollama + DB
    POST /api/v1/upload-csv               -> parse un CSV bancaire
    POST /api/v1/classify                 -> classification PCG via Ollama
    POST /api/v1/transactions/validate    -> validation des transactions + écritures
    GET  /api/v1/balance                  -> Balance Générale
    GET  /api/v1/export/fec               -> FEC DGFiP (TAB, UTF-8 BOM)
    GET  /api/v1/documents/balance-sheet  -> Bilan (HTML A4 ou PDF)
    GET  /api/v1/documents/income-statement -> Compte de résultat (HTML A4 ou PDF)
    GET  /api/v1/documents/pv-ag          -> PV d'AG (HTML A4 ou PDF)
    GET  /api/v1/documents/confidentiality-> Mention confidentialité (HTML A4 ou PDF)
    GET  /api/v1/documents/export-pdf     -> Dossier complet en PDF

Exécution :
    uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
    (application locale : n'écouter sur le réseau, ex. 0.0.0.0, qu'avec
    AICOUNTING_API_TOKEN défini — décision D15)
"""

from __future__ import annotations

import csv
import io
import logging
import os
import re
import secrets
import unicodedata
from contextlib import asynccontextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any, Optional, Union

import anyio
import pandas as pd
from dotenv import load_dotenv
from fastapi import Body, FastAPI, File, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, Field, field_validator
from starlette.requests import Request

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
from app.services.classifier import TransactionClassifier          # noqa: E402
from app.services.accounting_engine import AccountingEngine        # noqa: E402
from app.services.fec_generator import FECGenerator                # noqa: E402
from app.services.financial_statements import (                    # noqa: E402
    generate_balance_sheet,
    generate_income_statement,
)
from app.services.inpi_documents import (                          # noqa: E402
    render_bilan,
    render_compte_resultat,
    render_pv_ag,
    render_confidentialite,
    html_to_pdf,
    build_brand,
)
from app.models.database import init_db, close_db, get_db          # noqa: E402

# ---------------------------------------------------------------------------
# Application FastAPI
# ---------------------------------------------------------------------------
@asynccontextmanager
async def _lifespan(_app: FastAPI):
    """Cycle de vie (remplace les on_event dépréciés) : _startup / _shutdown
    sont définies plus bas et résolues à l'exécution."""
    await _startup()
    try:
        yield
    finally:
        await _shutdown()


app = FastAPI(
    lifespan=_lifespan,
    title="AICOUNTING API",
    description=(
        "Comptabilité automatisée pour société française — classification "
        "des libellés bancaires vers le Plan Comptable Général (PCG) via LLM local (Ollama), "
        "moteur partie double déterministe, export FEC DGFiP et documents de dépôt INPI."
    ),
    version="1.1.0",
    docs_url="/docs",
    redoc_url="/redoc",
)

# ---------------------------------------------------------------------------
# CORS (frontend Next.js sur http://localhost:3000) — P1 #17 : garde-fou "*"
# ---------------------------------------------------------------------------
# "*" est INCOMPATIBLE avec allow_credentials=True (vol de données possible
# depuis n'importe quelle origine) : on refuse et on retombe sur localhost.
DEFAULT_CORS_ORIGINS = "http://localhost:3000,http://127.0.0.1:3000"


def _validate_cors_origins(raw: Optional[str] = None) -> list[str]:
    """Valide CORS_ALLOWED_ORIGINS : rejette '*' (allow_credentials=True) et
    retourne une liste d'origines sûres (fallback localhost)."""
    _origins = [
        o.strip()
        for o in (raw if raw is not None
                  else os.getenv("CORS_ALLOWED_ORIGINS", DEFAULT_CORS_ORIGINS)).split(",")
        if o.strip()
    ]
    if "*" in _origins:
        logger.critical(
            "CORS_ALLOWED_ORIGINS contient '*' — désactivé en production, "
            "fallback sur localhost:3000"
        )
        _origins = ["http://localhost:3000"]
    return _origins or ["http://localhost:3000"]


ALLOWED_ORIGINS = _validate_cors_origins()

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ---------------------------------------------------------------------------
# Authentification Bearer token (P0 #6)
# ---------------------------------------------------------------------------
# Jeton d'accès à l'API (laisser vide en dev pour désactiver l'auth).
# Comparaison constante via secrets.compare_digest (anti timing-attack).
API_TOKEN = os.getenv("AICOUNTING_API_TOKEN", "")

# Routes publiques, accessibles sans jeton.
PUBLIC_PATHS = {"/", "/health", "/docs", "/openapi.json", "/redoc"}


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    """Exige un header ``Authorization: Bearer <AICOUNTING_API_TOKEN>`` sur
    toutes les routes non publiques dès qu'un token est configuré.

    ⚠️ Ajouté APRÈS le CORSMiddleware : Starlette applique les middlewares
    dans l'ordre inverse de leur ajout, donc la chaîne d'exécution est
    CORS -> Auth -> route (les réponses 401 passent par CORS et sont
    correctement lisible par le frontend).
    """
    # Les requêtes OPTIONS (preflight CORS) ne portent jamais d'Authorization.
    if (
        API_TOKEN
        and request.method != "OPTIONS"
        and request.url.path not in PUBLIC_PATHS
    ):
        auth_header = request.headers.get("Authorization", "")
        if not auth_header.startswith("Bearer ") or not secrets.compare_digest(
            auth_header[7:], API_TOKEN
        ):
            return JSONResponse(
                status_code=401,
                content={"detail": "Non autorisé"},
            )
    return await call_next(request)


# ---------------------------------------------------------------------------
# Cycle de vie : base Prisma/SQLite au startup + réhydratation du moteur
# ---------------------------------------------------------------------------
def _company_row_to_info(row: dict) -> dict:
    """Ligne "Company" (base) -> dict au format CompanyInfo (clés présentes
    uniquement : les valeurs par défaut des documents s'appliquent au reste).
    Le logo n'est pas stocké en base : il n'est pas restauré."""
    mapping = {
        "name": "name", "legal_form": "legalForm", "address": "address",
        "city": "city", "rcs": "rcs", "siret": "siret",
        "vat_number": "vatNumber", "manager": "manager",
    }
    info = {k: row[col] for k, col in mapping.items() if row.get(col) not in (None, "")}
    if row.get("capital") is not None:
        info["capital"] = f"{Decimal(str(row['capital'])):.2f}"
    return info


async def _startup() -> None:
    global _company_info
    try:
        await init_db()
    except Exception as exc:  # jamais bloquant au démarrage
        logger.error("Initialisation base de données échouée : %s", exc)
        return
    # Réhydratation du moteur comptable depuis la base (conservation légale
    # des écritures, art. L.123-22 C. com.) — jamais bloquante non plus.
    # Mono-société (D13) : on restaure la société active et SEULEMENT son
    # journal (sinon les écritures d'autres sociétés seraient chargées).
    try:
        company = await get_db().get_active_company()
        if company is not None:
            _company_info = _company_row_to_info(company)
            n_companies = await get_db().count_companies()
            if n_companies > 1:
                logger.warning(
                    "%d sociétés en base : seule la société active « %s » est chargée "
                    "(base peut-être dupliquée par une version antérieure — décision D17)",
                    n_companies, company.get("name"))
        rows = await get_db().load_entries(company["id"] if company else None)
        if rows:
            n = get_engine().hydrate(rows)
            logger.info("Engine réhydraté : %d écriture(s) depuis la base", n)
    except Exception as exc:
        logger.error("Réhydratation du moteur échouée : %s — mode mémoire uniquement", exc)


async def _shutdown() -> None:
    try:
        await close_db()
    except Exception as exc:
        logger.warning("Fermeture base de données : %s", exc)


# Singletons métier ----------------------------------------------------------
_classifier: Optional[TransactionClassifier] = None
_engine = AccountingEngine()          # moteur comptable déterministe (mémoire)
_fec = FECGenerator(journal_code="BQ", journal_lib="Banque")


def get_classifier() -> TransactionClassifier:
    global _classifier
    if _classifier is None:
        logger.info("Initialisation du TransactionClassifier (LLM local Ollama)…")
        _classifier = TransactionClassifier()
    return _classifier


def get_engine() -> AccountingEngine:
    return _engine


# ---------------------------------------------------------------------------
# Normalisation / Parsing CSV
# ---------------------------------------------------------------------------
COLUMN_ALIASES: dict[str, list[str]] = {
    "date": ["date", "datedevaleur", "datedecomptabilite", "data", "fechasaldo"],
    "libelle": ["libelle", "description", "concept", "remise", "reference", "memo"],
    "debit": ["debit", "montantde", "paiement", "sortie", "withdrawal"],
    "credit": ["credit", "montantpour", "encaissement", "entree", "deposit"],
}


def _normalize_header(name: str) -> str:
    name = unicodedata.normalize("NFKD", str(name))
    name = name.encode("ascii", "ignore").decode("ascii").lower()
    return re.sub(r"[^a-z0-9]", "", name)


AMBIGUOUS_SEPARATOR = (
    "séparateur ambigu (décimales ou milliers ?) — lu comme séparateur décimal"
)
UNREADABLE_AMOUNT = "montant illisible — lu comme 0"


def _parse_amount_detail(value: Any) -> tuple[float, Optional[str]]:
    """Convertit un montant ("1 234,56", "1,234.56", "-1.234,56 €", "(12,30)")
    en float et retourne aussi un avertissement éventuel (None si aucun).

    Règles :
      - « . » ET « , » présents : le DERNIER est le séparateur décimal ;
      - un seul type de séparateur répété (« 1.234.567 ») : milliers ;
      - un seul séparateur suivi d'exactement 3 chiffres (« 1.234 », « 1,234 »)
        est ambigu : lu comme décimal (comportement historique) + avertissement ;
      - valeur illisible : 0.0 + avertissement (jamais d'erreur silencieuse).
    """
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return 0.0, None
    if isinstance(value, (int, float)):
        return float(value), None
    s = str(value).strip()
    if not s or s.lower() in ("nan", "none", "-"):
        return 0.0, None
    s = unicodedata.normalize("NFKD", s).replace("€", "").replace("EUR", "", 1)
    s = re.sub(r"[^\d,.\-()]", "", s)
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()")
    warning: Optional[str] = None
    if "." in s and "," in s:
        dec = "." if s.rfind(".") > s.rfind(",") else ","
        thousands = "," if dec == "." else "."
        s = s.replace(thousands, "").replace(dec, ".")
    elif "." in s or "," in s:
        sep = "," if "," in s else "."
        parts = s.split(sep)
        if len(parts) > 2:
            if not all(len(p) == 3 for p in parts[1:]):
                logger.warning("Montant non parsé : %r -> 0.0", value)
                return 0.0, UNREADABLE_AMOUNT
            s = "".join(parts)
        else:
            if len(parts[1]) == 3 and parts[0].lstrip("-") not in ("", "0"):
                warning = AMBIGUOUS_SEPARATOR
            s = parts[0] + "." + parts[1]
    try:
        amount = float(s) if s else 0.0
    except ValueError:
        logger.warning("Montant non parsé : %r -> 0.0", value)
        return 0.0, UNREADABLE_AMOUNT
    return (-amount if neg else amount), warning


def _parse_amount(value: Any) -> float:
    """Montant seul (sans avertissement) — voir _parse_amount_detail."""
    return _parse_amount_detail(value)[0]


def _parse_dates(series: pd.Series) -> pd.Series:
    parsed = pd.to_datetime(series, dayfirst=True, errors="coerce", utc=True)
    if parsed.isna().all():
        parsed = pd.to_datetime(series, dayfirst=False, errors="coerce", utc=True)
    return parsed


def parse_bank_csv(content: bytes, filename: str = "<memory>",
                   warnings: Optional[list[str]] = None) -> list[dict]:
    """
    Parse un contenu CSV bancaire (UTF-8 / Latin-1, délimiteur auto-détecté)
    et retourne une liste de transactions normalisées :
        {id, date, libelle, debit, credit, montant}
    Lève ValueError si le format est invalide/incomplet.

    `warnings` (optionnel) reçoit les anomalies NON bloquantes, par ligne :
    dates illisibles (ligne ignorée), montants illisibles ou ambigus. Les
    numéros de ligne comptent l'en-tête comme ligne 1 (lignes vides ignorées).
    """
    if warnings is None:
        warnings = []
    text: Optional[str] = None
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            text = content.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise ValueError("Impossible de décoder le fichier (UTF-8 / Latin-1 testés).")

    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
        delimiter = dialect.delimiter
    except Exception:
        delimiter = ";" if text.count(";") > text.count(",") else ","

    try:
        df = pd.read_csv(io.StringIO(text), sep=delimiter, dtype=str, engine="python")
    except Exception as exc:
        raise ValueError(f"CSV illisible par pandas : {exc}") from exc

    if df.empty:
        raise ValueError("Le fichier CSV est vide.")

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

    raw_dates = df["date"].copy()
    df["date"] = _parse_dates(df["date"])
    bad_dates = int(df["date"].isna().sum())
    if bad_dates == len(df):
        raise ValueError("Aucune date valide détectée dans la colonne 'Date'.")
    if bad_dates:
        for idx in df.index[df["date"].isna()]:
            warnings.append(
                f"Ligne {int(idx) + 2} : date illisible « {raw_dates[idx]} » — ligne ignorée."
            )
        df = df.dropna(subset=["date"])

    df["libelle"] = df["libelle"].fillna("").astype(str).str.strip()
    for col, label in (("debit", "Débit"), ("credit", "Crédit")):
        parsed = {}
        for idx, raw in df[col].items():
            amount, warn = _parse_amount_detail(raw)
            parsed[idx] = amount
            if warn:
                warnings.append(f"Ligne {int(idx) + 2}, {label} « {raw} » : {warn}.")
        df[col] = pd.Series(parsed, dtype="float64").abs()
    df = df.sort_values("date").reset_index(drop=True)

    transactions: list[dict] = []
    for idx, row in df.iterrows():
        transactions.append(
            {
                "id": int(idx) + 1,
                "date": row["date"].strftime("%Y-%m-%d"),
                "libelle": str(row["libelle"]),
                "debit": round(float(row["debit"]), 2),
                "credit": round(float(row["credit"]), 2),
                "montant": round(float(row["credit"] - row["debit"]), 2),
            }
        )
    logger.info("CSV '%s' : %d transaction(s) normalisée(s), %d avertissement(s)",
                filename, len(transactions), len(warnings))
    return transactions


# ---------------------------------------------------------------------------
# Modèles Pydantic
# ---------------------------------------------------------------------------
class Transaction(BaseModel):
    id: int
    date: str
    libelle: str
    debit: float
    credit: float
    montant: float
    compte_pcg: Optional[str] = None
    libelle_compte: Optional[str] = None
    confidence: Optional[float] = None
    explication: Optional[str] = None
    statut: Optional[str] = None


class UploadCSVResponse(BaseModel):
    status: str = "success"
    filename: str
    nb_transactions: int
    total_debit: float
    total_credit: float
    solde: float
    transactions: list[Transaction]
    # Anomalies non bloquantes du parsing (dates illisibles -> lignes ignorées,
    # montants illisibles ou ambigus), à afficher à l'utilisateur.
    warnings: list[str] = Field(default_factory=list)


class ClassifyRequest(BaseModel):
    transactions: list[Transaction] = Field(..., min_length=1)


class ValidateItem(BaseModel):
    id: int
    compte_pcg: Optional[str] = None      # correction manuelle éventuelle
    validated: bool = True
    # Champs du payload frontend (validateTransactions dans api.ts) :
    # transmis directement dans "transactions", sans "source" séparée.
    date: Optional[str] = None
    libelle: Optional[str] = None
    debit: Union[float, str] = 0
    credit: Union[float, str] = 0


def _frontend_item_to_source(item: "ValidateItem") -> dict:
    """Convertit un item du payload frontend en transaction complète
    exploitable par le moteur comptable (fallback sans 'source')."""
    try:
        debit = float(item.debit or 0)
    except (TypeError, ValueError):
        debit = 0.0
    try:
        credit = float(item.credit or 0)
    except (TypeError, ValueError):
        credit = 0.0
    return {
        "id": item.id,
        "date": item.date or "",
        "libelle": item.libelle or "",
        "debit": debit,
        "credit": credit,
        "montant": round(credit - debit, 2),
        "compte_pcg": item.compte_pcg,
    }


class ValidateRequest(BaseModel):
    transactions: list[ValidateItem] = Field(..., min_length=1)
    source: Optional[list[Transaction]] = None  # transactions complètes (avec montants)
    tva_included: bool = True
    tva_rate: str = "20.0"


class CompanyInfo(BaseModel):
    name: str = "MA SOCIETE"
    legal_form: str = "SAS"
    capital: str = "1 000.00"
    address: str = "1 rue de l'Exemple, 75001 Paris"
    city: str = "Paris"
    rcs: str = "—"
    siret: str = "—"
    vat_number: str = "—"
    manager: str = "Le Président"
    # Logo en data URI base64 (ex. "data:image/png;base64,iVBORw0…").
    # Injecté tel quel dans les templates (page 1) et le headerTemplate
    # Chromium — limité à 1 Mo pour éviter les payloads démesurés.
    logo_data_uri: str = ""

    @field_validator("capital")
    @classmethod
    def _validate_capital(cls, v: str) -> str:
        """Refuse un capital non numérique (422) au lieu de laisser la
        persistance échouer silencieusement ; la saisie est conservée telle
        quelle pour l'affichage (« 1 000,00 » reste « 1 000,00 »)."""
        from app.models.database import parse_capital
        try:
            parse_capital(v)
        except ValueError as exc:
            raise ValueError(
                "Capital social invalide : saisir un montant, ex. « 1 000,00 »."
            ) from exc
        return v

    @field_validator("logo_data_uri")
    @classmethod
    def _validate_logo(cls, v: str) -> str:
        v = (v or "").strip()
        if not v:
            return ""
        if not v.startswith("data:image/"):
            raise ValueError(
                "Le logo doit être une data URI d'image "
                "(ex. 'data:image/png;base64,…')."
            )
        if len(v.encode("utf-8")) > 1_000_000:
            raise ValueError(
                "Logo trop volumineux : la data URI dépasse 1 Mo "
                f"({len(v.encode('utf-8')) // 1024} Ko). "
                "Réduisez l'image ou utilisez un PNG/SVG plus léger."
            )
        return v


# Cache des dernières transactions classifiées (session de travail)
_last_classified: list[dict] = []
_company_info: dict = {}


def _persistence_status() -> str:
    """Statut de persistance courant : "persisted" si la base SQLite est
    connectée (les écritures survivent au redémarrage), sinon "memory_only"
    (session volatile — mode dégradé). Champ additif des réponses API."""
    try:
        db = get_db()
        return "persisted" if db.mode in ("aiosqlite", "prisma") else "memory_only"
    except Exception:
        return "memory_only"

# ---------------------------------------------------------------------------
# Progression de la classification (polling frontend GET /api/v1/classify/progress)
# ---------------------------------------------------------------------------
# NOTE d'architecture : AICOUNTING est une application LOCALE MONO-UTILISATEUR
# (Ollama sur la machine, aucune authentification multi-comptes en production).
# Un état module global est donc acceptable ici : il n'existe jamais plus d'une
# classification concurrente. En cas de déploiement multi-utilisateurs, il
# faudrait keyed cet état par session/job id (ex. dict[run_id, ...]).
_CLASSIFY_PROGRESS: dict = {"total": 0, "done": 0, "running": False}


# ---------------------------------------------------------------------------
# Routes méta
# ---------------------------------------------------------------------------
@app.get("/", tags=["meta"])
async def root() -> dict:
    return {
        "app": "AICOUNTING API",
        "version": app.version,
        "docs": "/docs",
        "endpoints": [
            "/health",
            "/api/v1/upload-csv",
            "/api/v1/classify",
            "/api/v1/transactions/validate",
            "/api/v1/balance",
            "/api/v1/export/fec",
            "/api/v1/documents/balance-sheet",
            "/api/v1/documents/income-statement",
            "/api/v1/documents/pv-ag",
            "/api/v1/documents/confidentiality",
            "/api/v1/documents/export-pdf",
        ],
    }


@app.get("/health", tags=["meta"])
async def health() -> JSONResponse:
    classifier = get_classifier()
    ollama_ok = False
    try:
        ollama_ok = classifier.llm.health_check()
    except Exception:
        pass
    db_health = await get_db().health() if get_db()._aiosqlite else {"connected": False}
    payload = {
        "status": "ok" if ollama_ok else "degraded",
        "ollama_reachable": ollama_ok,
        "models": {"fast": classifier.llm.fast_model, "complex": classifier.llm.complex_model},
        "database": db_health,
        "journal_entries": len(get_engine().entries),
    }
    return JSONResponse(status_code=200, content=payload)


# ---------------------------------------------------------------------------
# CSV / Classification
# ---------------------------------------------------------------------------
@app.post("/api/v1/upload-csv", response_model=UploadCSVResponse,
          response_model_exclude_none=True, tags=["csv"],
          summary="Uploader et parser un CSV bancaire")
async def upload_csv(file: UploadFile = File(...)) -> UploadCSVResponse:
    if not file.filename or not file.filename.lower().endswith((".csv", ".txt")):
        raise HTTPException(
            status_code=400,
            detail="Type de fichier non supporté. Fournir un fichier .csv",
        )

    # --- P1 #10 : garde content-type (types texte/CSV acceptés) ------------
    if file.content_type not in (
        "text/csv", "text/plain",
        "application/vnd.ms-excel",
        "text/tab-separated-values", None
    ):
        raise HTTPException(status_code=415, detail="Type de fichier non supporté.")

    # --- P1 #10 : sanitisation du nom de fichier (anti path traversal / XSS)
    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", Path(file.filename).name)[:120]

    max_bytes = int(os.getenv("MAX_UPLOAD_SIZE_MB", "10")) * 1024 * 1024
    # Lecture bornée : on ne charge jamais plus de max_bytes + 1 en mémoire
    # (anti DoS mémoire sur fichiers volumineux).
    content = await file.read(max_bytes + 1)
    if len(content) > max_bytes:
        raise HTTPException(status_code=413, detail="Fichier trop volumineux.")
    if not content.strip():
        raise HTTPException(status_code=400, detail="Le fichier est vide.")

    parse_warnings: list[str] = []
    try:
        # P1 #8 : parsing CPU-bound (pandas) hors de l'event loop.
        transactions = await anyio.to_thread.run_sync(
            lambda: parse_bank_csv(content, safe_name, parse_warnings)
        )
    except ValueError as exc:
        # Message d'entrée utilisateur attendu (colonnes manquantes, encodage…)
        raise HTTPException(status_code=422, detail=str(exc))
    except Exception:
        logger.exception("Échec du traitement du fichier CSV '%s'", safe_name)
        raise HTTPException(status_code=500,
                            detail="Erreur interne lors du traitement du fichier CSV.")
    if not transactions:
        raise HTTPException(status_code=422, detail="Aucune transaction exploitable trouvée.")

    return UploadCSVResponse(
        filename=safe_name,
        nb_transactions=len(transactions),
        total_debit=round(sum(t["debit"] for t in transactions), 2),
        total_credit=round(sum(t["credit"] for t in transactions), 2),
        solde=round(sum(t["montant"] for t in transactions), 2),
        transactions=[Transaction(**t) for t in transactions],
        warnings=parse_warnings,
    )


@app.post("/api/v1/classify", tags=["classification"],
          summary="Classifie des transactions vers le PCG via le LLM local")
async def classify(request: ClassifyRequest) -> JSONResponse:
    """Classifie les transactions et expose la progression via _CLASSIFY_PROGRESS.

    Le frontend poll GET /api/v1/classify/progress pendant l'exécution (qui peut
    durer plusieurs minutes avec le LLM local) pour afficher une barre de
    progression RÉELLE en pourcentage.
    """
    global _last_classified
    classifier = get_classifier()

    txs = [t.model_dump() for t in request.transactions]
    # Initialisation de l'état de progression (mono-utilisateur : global OK,
    # voir commentaire sur _CLASSIFY_PROGRESS).
    _CLASSIFY_PROGRESS["total"] = len(txs)
    _CLASSIFY_PROGRESS["done"] = 0
    _CLASSIFY_PROGRESS["running"] = True

    def _on_progress(done: int, total: int) -> None:
        _CLASSIFY_PROGRESS["done"] = done
        _CLASSIFY_PROGRESS["total"] = total

    try:
        # P1 #8 : classification bloquante (LLM/Ollama) hors de l'event loop.
        results = await anyio.to_thread.run_sync(
            classifier.classify_transactions, txs, _on_progress
        )
    except Exception:
        # P0 #3 : jamais exposer l'exception brute (chemins, hôtes, stack) au client.
        logger.exception("Échec de la classification")
        raise HTTPException(status_code=500,
                            detail="Erreur interne lors de la classification.")
    finally:
        _CLASSIFY_PROGRESS["running"] = False

    _last_classified = results
    # Persistance best-effort — statut exposé dans la réponse API :
    #   "persisted"     : transactions écrites en base (survivent au redémarrage)
    #   "memory_only"   : échec de persistance, session volatile (mode mémoire)
    try:
        company = await get_db().ensure_company(_company_info or {"name": "MA SOCIETE"})
        await get_db().save_transactions(company["id"], results)
        persistence = "persisted"
    except Exception as exc:
        logger.warning("Persistance classification ignorée : %s", exc)
        persistence = "memory_only"

    summary = {
        "total": len(results),
        "auto_validated": sum(1 for r in results if r["statut"] == "auto_validated"),
        "needs_review": sum(1 for r in results if r["statut"] == "needs_review"),
    }
    return JSONResponse({"status": "success", "summary": summary,
                         "results": results, "persistence": persistence})


@app.get("/api/v1/classify/progress", tags=["classification"],
         summary="Progression en cours de la classification PCG (%)")
async def classify_progress() -> dict:
    """Retourne l'état courant de la classification (polling frontend).

    Mono-utilisateur local : lecture directe de l'état module _CLASSIFY_PROGRESS.
    percent = 0 si total nul (évite toute division par zéro).
    """
    total = int(_CLASSIFY_PROGRESS.get("total", 0))
    done = int(_CLASSIFY_PROGRESS.get("done", 0))
    percent = int(round(done * 100 / total)) if total > 0 else 0
    return {
        "running": bool(_CLASSIFY_PROGRESS.get("running", False)),
        "total": total,
        "done": done,
        "percent": max(0, min(100, percent)),
    }


# ---------------------------------------------------------------------------
# Validation -> écritures comptables (moteur déterministe)
# ---------------------------------------------------------------------------
@app.post("/api/v1/transactions/validate", tags=["comptabilite"],
          summary="Valide les transactions et génère les écritures en partie double")
async def validate_transactions(request: ValidateRequest) -> JSONResponse:
    engine = get_engine()

    # Source : body "source" fourni, sinon fallback sur les items enrichis
    # (payload réel du frontend : date/libelle/debit/credit dans chaque item),
    # sinon cache de la dernière classification.
    if request.source:
        source = [t.model_dump() for t in request.source]
    else:
        enriched = [
            _frontend_item_to_source(item)
            for item in request.transactions
            if item.date is not None or item.libelle is not None
            or float(item.debit or 0) != 0 or float(item.credit or 0) != 0
        ]
        source = enriched if enriched else list(_last_classified)
    if not source:
        return JSONResponse(
            status_code=200,
            content={
                "status": "warning",
                "entries_created": 0,
                "compte_corrected": 0,
                "rejected": len(request.transactions),
                "journal_balanced": True,
                "total_entries_in_journal": len(engine.entries),
                "persistence": _persistence_status(),
                "warning": (
                    "Aucune source exploitable : fournir 'source' ou des items "
                    "complets (date, libelle, debit, credit), ou appeler /classify d'abord."
                ),
            },
        )
    by_id = {int(t["id"]): t for t in source}

    to_post: list[dict] = []
    corrected = rejected = 0
    errors: list[dict] = []
    for item in request.transactions:
        tx = by_id.get(item.id)
        if tx is None or not item.validated:
            rejected += 1
            errors.append({"id": item.id, "raison": (
                "transaction introuvable dans la source" if tx is None
                else "non validée par l'utilisateur")})
            continue
        if item.compte_pcg:
            tx = {**tx, "compte_pcg": item.compte_pcg}
            corrected += 1
        to_post.append(tx)

    if not to_post:
        raise HTTPException(status_code=422, detail="Aucune transaction validée à enregistrer.")

    try:
        # P1 #8 : moteur comptable (CPU) hors de l'event loop.
        entries = await anyio.to_thread.run_sync(
            lambda: engine.import_transactions(
                to_post, tva_included=request.tva_included, tva_rate=request.tva_rate
            )
        )
    except Exception:
        # P0 #3 : détail interne journalisé uniquement, jamais exposé au client.
        logger.exception("Échec de génération des écritures")
        raise HTTPException(status_code=500,
                            detail="Erreur interne lors de la génération des écritures.")

    # Persistance best-effort du JOURNAL (écritures + lignes) : sans elle les
    # écritures vivent uniquement en mémoire et sont perdues au redémarrage
    # (conservation légale 10 ans, art. L.123-22 C. com.). Le statut exact est
    # exposé dans la réponse via "persistence".
    persistence = "memory_only"
    try:
        company = await get_db().ensure_company(_company_info or {"name": "MA SOCIETE"})
        await get_db().save_journal_entries(engine.entries, company["id"])
        persistence = "persisted"
    except Exception as exc:
        logger.warning("Persistance journal ignorée : %s", exc)

    # Rejets du moteur (compte invalide, opération soldée, montant nul…) :
    # jusqu'ici silencieux côté client, désormais détaillés par transaction.
    stats = getattr(engine, "last_import", {}) or {}
    engine_rejects = list(stats.get("rejets", []))
    errors.extend(engine_rejects)
    rejected += len(engine_rejects)

    return JSONResponse({
        "status": "success" if not errors else "partial",
        "entries_created": len(entries),
        "compte_corrected": corrected,
        "rejected": rejected,
        "errors": errors,
        "invalid_accounts": int(stats.get("nb_comptes_invalides", 0)),
        "skipped": int(stats.get("nb_soulees", 0)) + int(stats.get("nb_ignorees", 0)),
        "netted": int(stats.get("nb_ambigues", 0)),
        "journal_balanced": all(e.is_balanced() for e in entries),
        "total_entries_in_journal": len(engine.entries),
        "persistence": persistence,
    })


# ---------------------------------------------------------------------------
# Balance & FEC
# ---------------------------------------------------------------------------
@app.get("/api/v1/balance", tags=["comptabilite"], summary="Balance Générale")
async def balance() -> dict:
    engine = get_engine()
    bal = engine.generate_balance()
    totals = engine.class_totals()
    # Totaux calculés depuis le moteur Decimal : somme des lignes D et C de
    # toutes les écritures du journal (jamais de float -> comparaison exacte).
    total_debit = sum((e.total_debit for e in engine.entries), Decimal("0.00"))
    total_credit = sum((e.total_credit for e in engine.entries), Decimal("0.00"))
    return {
        "status": "success",
        "balance": bal,
        "par_classe": {k: str(v) for k, v in totals.items()},
        "nb_ecritures": len(engine.entries),
        "total_debit": f"{total_debit:.2f}",
        "total_credit": f"{total_credit:.2f}",
        # Comparaison DECIMAL stricte — un journal vide est équilibré par convention.
        "is_balanced": bool(total_debit == total_credit),
        "empty": len(engine.entries) == 0,
    }


@app.get("/api/v1/export/fec", tags=["export"], summary="Export FEC conforme DGFiP")
async def export_fec(
    year: str = Query(default="", description="Année de l'exercice (JJJJ)"),
    check: bool = Query(default=False, description="Inclure le rapport d'auto-contrôle en JSON"),
):
    engine = get_engine()
    if not engine.entries:
        raise HTTPException(status_code=422, detail="Aucune écriture comptable à exporter.")
    try:
        # P1 #8 : génération + auto-contrôle FEC (CPU-bound) hors de l'event loop.
        fec_text, fec_bytes = await anyio.to_thread.run_sync(
            lambda: (_fec.generate(engine), _fec.generate_bytes(engine))
        )
        validation = await anyio.to_thread.run_sync(FECGenerator.validate, fec_text)
    except Exception:
        logger.exception("Échec de la génération du FEC")
        raise HTTPException(status_code=500,
                            detail="Erreur interne lors de la génération du FEC.")
    if check:
        return {"status": "success", "validation": validation, "apercu": fec_text[:2000]}
    if not validation["ok"]:
        logger.warning("FEC auto-contrôle : %s", validation["erreurs"])
    filename = f"FEC{year}.txt" if year else "FEC.txt"
    return Response(
        content=fec_bytes,                            # UTF-8 AVEC BOM
        media_type="text/tab-separated-values; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ---------------------------------------------------------------------------
# Documents INPI
# ---------------------------------------------------------------------------
async def _render_doc_pdf(html: str, basename: str) -> Response:
    """P1 #8 : rendu PDF (WeasyPrint, repli Chromium/Playwright) exécuté dans un thread.

    html_to_pdf gère le double moteur : l'OSError WeasyPrint (GTK3 absent,
    typiquement sous Windows) ne remonte plus en 500 — Chromium (Playwright)
    prend le relais avec le même rendu que l'aperçu navigateur. Seul
    RuntimeError("Aucun moteur PDF disponible") atteint ici : réponse 503
    explicite et actionnable plutôt qu'une erreur interne opaque.

    Branding « page patron » : en-tête (logo + nom + coordonnées) et pied de
    page (mentions légales + pagination Page N/M) RÉPÉTÉS SUR CHAQUE PAGE,
    construits depuis _company_info via build_brand() :
      - Chromium : headerTemplate/footerTemplate — STYLES INLINE UNIQUEMENT
        (contrainte Chromium : ni classes CSS ni feuille externe) + marges
        top 20mm / bottom 16mm obligatoires, sinon l'en-tête/pied sont rognés ;
      - WeasyPrint : bloc @page margin boxes injecté dans <head>.
    ⚠️ Limitation connue : si Chromium n'affiche pas l'image data-URI dans le
    headerTemplate, dégradation acceptée = en-tête texte répété sur chaque
    page + logo visible sur la page 1 (bloc brandé des templates Jinja).
    """
    brand = build_brand(_company_info) if _company_info else None
    try:
        pdf = await anyio.to_thread.run_sync(
            lambda: html_to_pdf(html, brand=brand)
        )
    except RuntimeError as exc:       # aucun moteur PDF (weasyprint ET chromium absents)
        logger.warning("PDF indisponible (%s)", exc)
        raise HTTPException(
            status_code=503,
            detail=(
                "Moteur PDF indisponible : exécutez 'pip install -r requirements.txt' "
                "puis 'python -m playwright install chromium' "
                "(ou installez GTK3 pour WeasyPrint)."
            ),
        ) from exc
    except Exception:
        logger.exception("Échec du rendu PDF '%s'", basename)
        raise HTTPException(status_code=500,
                            detail="Erreur interne lors du rendu PDF.")
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{basename}.pdf"'},
    )


async def _doc_or_pdf(html: str, fmt: str, basename: str) -> Response:
    """Retourne le HTML demandé, ou le PDF rendu hors event loop si fmt=pdf."""
    if fmt.lower() == "pdf":
        return await _render_doc_pdf(html, basename)
    return HTMLResponse(html)


@app.post("/api/v1/documents/company", tags=["documents"],
          summary="Définit les informations société utilisées dans les documents")
async def set_company(info: CompanyInfo) -> dict:
    global _company_info
    _company_info = info.model_dump()
    try:
        await get_db().upsert_company(_company_info)
    except Exception as exc:
        logger.warning("Persistance société ignorée : %s", exc)
    return {"status": "success", "company": _company_info}


@app.get("/api/v1/documents/company", tags=["documents"],
         summary="Informations société courantes (logo inclus) — pré-remplissage frontend")
async def get_company() -> dict:
    """Retourne le cache _company_info courant (champs + logo_data_uri).

    Vide ({}) si aucune société enregistrée : le frontend applique alors ses
    propres valeurs par défaut.
    """
    return {"status": "success", "company": dict(_company_info)}


@app.get("/api/v1/documents/balance-sheet", tags=["documents"],
         summary="Bilan (HTML imprimable A4 ou PDF)")
async def document_balance_sheet(
    format: str = Query("html", pattern="^(html|pdf)$"),
) -> Response:
    # P1 #8 : calculs états financiers (CPU) hors de l'event loop.
    bilan = await anyio.to_thread.run_sync(generate_balance_sheet, get_engine())
    html = await anyio.to_thread.run_sync(render_bilan, bilan, _company_info)
    return await _doc_or_pdf(html, format, "bilan")


@app.get("/api/v1/documents/income-statement", tags=["documents"],
         summary="Compte de résultat + SIG (HTML A4 ou PDF)")
async def document_income_statement(
    format: str = Query("html", pattern="^(html|pdf)$"),
) -> Response:
    # P1 #8 : calculs + rendu hors de l'event loop.
    cr = await anyio.to_thread.run_sync(generate_income_statement, get_engine())
    html = await anyio.to_thread.run_sync(render_compte_resultat, cr, _company_info)
    return await _doc_or_pdf(html, format, "compte_resultat")


@app.get("/api/v1/documents/pv-ag", tags=["documents"],
         summary="PV d'AG (résolutions rédigées par LLM qwen2.5:32b, fallback textes standards)")
async def document_pv_ag(
    format: str = Query("html", pattern="^(html|pdf)$"),
    use_llm: bool = Query(True, description="Rédiger via Ollama (sinon textes standards)"),
) -> Response:
    from app.services.inpi_documents import DEFAULT_FISCAL_YEAR
    # P1 #8 : calculs + rédaction LLM + rendu hors de l'event loop.
    bilan = await anyio.to_thread.run_sync(generate_balance_sheet, get_engine())
    cr = await anyio.to_thread.run_sync(generate_income_statement, get_engine())
    resolutions = None
    if use_llm:
        try:
            from app.services.llm_document_writer import LLMDocumentWriter

            def _write_pv() -> dict:
                writer = LLMDocumentWriter()
                return writer.write_pv_ag(_company_info, DEFAULT_FISCAL_YEAR, bilan, cr)

            resolutions = (await anyio.to_thread.run_sync(_write_pv))["resolutions"]
        except Exception as exc:
            logger.warning("LLM documents indisponible (%s) -> textes standards", exc)
    html = await anyio.to_thread.run_sync(
        lambda: render_pv_ag(bilan, cr, _company_info, llm_resolutions=resolutions)
    )
    return await _doc_or_pdf(html, format, "pv_ag")


@app.get("/api/v1/documents/confidentiality", tags=["documents"],
         summary="Mention / déclaration de confidentialité (HTML A4 ou PDF)")
async def document_confidentiality(
    format: str = Query("html", pattern="^(html|pdf)$"),
    use_llm: bool = Query(True),
) -> Response:
    from app.services.inpi_documents import DEFAULT_FISCAL_YEAR
    conf_html = None
    if use_llm:
        try:
            from app.services.llm_document_writer import LLMDocumentWriter
            # P1 #8 : appel LLM bloquant hors de l'event loop.
            conf_html = await anyio.to_thread.run_sync(
                lambda: LLMDocumentWriter().write_confidentiality(
                    _company_info, DEFAULT_FISCAL_YEAR
                )
            )
        except Exception as exc:
            logger.warning("LLM confidentialité indisponible (%s)", exc)
    html = await anyio.to_thread.run_sync(
        lambda: render_confidentialite(_company_info, llm_html=conf_html)
    )
    return await _doc_or_pdf(html, format, "confidentialite")


@app.get("/api/v1/documents/export-pdf", tags=["documents"],
         summary="Dossier complet (bilan + CR + PV AG + confidentialité) en PDF unique")
async def documents_export_pdf(
    use_llm: bool = Query(False, description="Activer la rédaction LLM des résolutions"),
) -> Response:
    from app.services.inpi_documents import DEFAULT_FISCAL_YEAR
    engine = get_engine()
    # P1 #8 : calculs des états financiers hors de l'event loop.
    bilan = await anyio.to_thread.run_sync(generate_balance_sheet, engine)
    cr = await anyio.to_thread.run_sync(generate_income_statement, engine)

    resolutions = None
    conf_text = None
    if use_llm:
        try:
            from app.services.llm_document_writer import LLMDocumentWriter

            def _write_docs() -> tuple:
                writer = LLMDocumentWriter()
                return (
                    writer.write_pv_ag(_company_info, DEFAULT_FISCAL_YEAR, bilan, cr)["resolutions"],
                    writer.write_confidentiality(_company_info, DEFAULT_FISCAL_YEAR),
                )

            resolutions, conf_text = await anyio.to_thread.run_sync(_write_docs)
        except Exception as exc:
            logger.warning("LLM documents indisponible (%s)", exc)

    # P1 #8 : rendus Jinja2 (CPU) hors de l'event loop.
    pages = list(await anyio.to_thread.run_sync(
        lambda: [
            render_bilan(bilan, _company_info),
            render_compte_resultat(cr, _company_info),
            render_pv_ag(bilan, cr, _company_info, llm_resolutions=resolutions),
            render_confidentialite(_company_info, llm_html=conf_text),
        ]
    ))
    try:
        from weasyprint import HTML as WHTML  # noqa: F401
        weasy_ok = True
    except (OSError, RuntimeError, ImportError) as exc:  # weasyprint/GTK absent
        logger.warning("WeasyPrint indisponible (%s) -> repli html_to_pdf", exc)
        weasy_ok = False

    def _render_pages() -> list[bytes]:
        """Rendu de chaque page en PDF (WeasyPrint si OK, sinon double moteur)."""
        if weasy_ok:
            return [WHTML(string=p).write_pdf() for p in pages]
        return [html_to_pdf(p) for p in pages]

    try:
        import pypdf

        def _merge_pdf() -> bytes:
            """P1 #8 : write_pdf() + fusion pypdf (très bloquants)."""
            writer_pdf = pypdf.PdfWriter()
            for pdf_bytes in _render_pages():
                reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
                for p in reader.pages:
                    writer_pdf.add_page(p)
            buf = io.BytesIO()
            writer_pdf.write(buf)
            return buf.getvalue()

        pdf_bytes = await anyio.to_thread.run_sync(_merge_pdf)
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={"Content-Disposition": 'inline; filename="dossier_inpi.pdf"'},
        )
    except ImportError:
        # pypdf absent : dégradation douce -> bilan seul en PDF
        logger.warning("pypdf indisponible -> export PDF partiel (bilan seul)")
        return await _render_doc_pdf(pages[0], "bilan")
    except HTTPException:
        raise
    except Exception:
        # P0 #3 : aucune stack trace / chemin exposé au client.
        logger.exception("Échec de l'export PDF du dossier INPI")
        raise HTTPException(status_code=500,
                            detail="Erreur interne lors de l'export PDF.")


# ---------------------------------------------------------------------------
# Gestion globale des erreurs non capturées
# ---------------------------------------------------------------------------
@app.exception_handler(Exception)
async def unhandled_exception_handler(request, exc: Exception) -> JSONResponse:  # noqa: ANN001
    logger.exception("Erreur non gérée sur %s %s", request.method, request.url.path)
    return JSONResponse(status_code=500, content={"status": "error",
                                                  "detail": "Erreur interne du serveur."})


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "app.main:app",
        # Local par défaut : les relevés bancaires ne sont pas exposés au
        # réseau (l'authentification est désactivée quand aucun jeton n'est
        # défini). Écouter sur le réseau exige un API_HOST explicite.
        host=os.getenv("API_HOST", "127.0.0.1"),
        port=int(os.getenv("API_PORT", "8000")),
        reload=os.getenv("API_RELOAD", "false").lower() in ("1", "true", "yes"),
    )
