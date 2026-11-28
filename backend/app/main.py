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
    uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
"""

from __future__ import annotations

import csv
import io
import logging
import os
import re
import secrets
import unicodedata
from pathlib import Path
from typing import Any, Optional, Union

import anyio
import pandas as pd
from dotenv import load_dotenv
from fastapi import Body, FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, Response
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
)
from app.models.database import init_db, close_db, get_db          # noqa: E402

# ---------------------------------------------------------------------------
# Application FastAPI
# ---------------------------------------------------------------------------
app = FastAPI(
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
# Validation des origines CORS (jamais "*" avec credentials -> fallback sûr)
# ---------------------------------------------------------------------------
DEFAULT_CORS_ORIGIN = "http://localhost:3000"


def _validate_cors_origins(raw: str) -> list[str]:
    """Valide la liste d'origines CORS fournie (env var CORS_ALLOWED_ORIGINS).

    - Rejette "*" et "null" : incompatibles avec allow_credentials=True
      (faille de sécurité) ; log CRITICAL et retourne le fallback sûr.
    - Retourne la liste des origines propres conservées sinon.
    """
    origins = [o.strip() for o in str(raw).split(",") if o.strip()]
    if not origins or "*" in origins or "null" in origins:
        logger.critical(
            "CORS_ALLOWED_ORIGINS invalide ou trop permissif (%r) : "
            "l'origine '*' est refusée car incompatible avec les credentials. "
            "Fallback sur %r.",
            raw, DEFAULT_CORS_ORIGIN,
        )
        return [DEFAULT_CORS_ORIGIN]
    return origins


# CORS (frontend Next.js sur http://localhost:3000)
ALLOWED_ORIGINS = _validate_cors_origins(
    os.getenv("CORS_ALLOWED_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000")
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ---------------------------------------------------------------------------
# Authentification Bearer (optionnelle) : middleware + comparaison temps constant
# ---------------------------------------------------------------------------
API_TOKEN: str = os.getenv("AICOUNTING_API_TOKEN", "")

PUBLIC_PATHS: set[str] = {"/", "/health", "/docs", "/redoc", "/openapi.json"}


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    """Exige un header 'Authorization: Bearer <token>' sur les routes /api/.

    - Token vide (AICOUNTING_API_TOKEN non défini) => auth désactivée (dev local).
    - Routes publiques (PUBLIC_PATHS) exemptées.
    - Pré-vol OPTIONS (CORS) exempté.
    - Comparaison via secrets.compare_digest (résistance temporelle).
    """
    if not API_TOKEN:
        return await call_next(request)
    path = request.url.path
    if request.method == "OPTIONS" or path in PUBLIC_PATHS or not path.startswith("/api/"):
        return await call_next(request)
    auth = request.headers.get("authorization", "")
    scheme, _, provided = auth.partition(" ")
    if scheme.lower() != "bearer" or not secrets.compare_digest(
        provided.strip(), API_TOKEN
    ):
        return JSONResponse(
            status_code=401,
            content={"status": "error", "detail": "Token d'authentification manquant ou invalide."},
            headers={"WWW-Authenticate": "Bearer"},
        )
    return await call_next(request)


def safe_name(filename: Optional[str]) -> str:
    """Assainit un nom de fichier uploadé : chemin, caractères de traversée
    et caractères interdits supprimés. Retourne 'upload.csv' si vide."""
    name = Path(str(filename or "")).name                      # strip chemins (../, /, \\)
    name = re.sub(r"[^A-Za-z0-9._\- ]", "_", name).strip(". ")  # anti-traversée / points leaders
    return name or "upload.csv"


# ---------------------------------------------------------------------------
# Cycle de vie : base Prisma/SQLite au startup
# ---------------------------------------------------------------------------
@app.on_event("startup")
async def _startup() -> None:
    try:
        await init_db()
    except Exception as exc:  # jamais bloquant au démarrage
        logger.error("Initialisation base de données échouée : %s", exc)


@app.on_event("shutdown")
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
    s = re.sub(r"[^\d,.\-()]", "", s)
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()").replace(" ", "")
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    try:
        amount = float(s) if s else 0.0
    except ValueError:
        logger.warning("Montant non parsé : %r -> 0.0", value)
        return 0.0
    return -amount if neg else amount


def _parse_dates(series: pd.Series) -> pd.Series:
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

    df["date"] = _parse_dates(df["date"])
    bad_dates = int(df["date"].isna().sum())
    if bad_dates == len(df):
        raise ValueError("Aucune date valide détectée dans la colonne 'Date'.")
    if bad_dates:
        df = df.dropna(subset=["date"])

    df["libelle"] = df["libelle"].fillna("").astype(str).str.strip()
    df["debit"] = df["debit"].map(_parse_amount).abs()
    df["credit"] = df["credit"].map(_parse_amount).abs()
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
    logger.info("CSV '%s' : %d transaction(s) normalisée(s)", filename, len(transactions))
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


# Cache des dernières transactions classifiées (session de travail)
_last_classified: list[dict] = []
_company_info: dict = {}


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
    # Garde content-type : accepter uniquement les types texte/CSV plausibles
    ctype = (file.content_type or "").lower().split(";")[0].strip()
    if ctype and ctype not in ("text/csv", "text/plain", "application/csv",
                               "application/vnd.ms-excel", ""):
        raise HTTPException(
            status_code=415,
            detail=f"Type MIME non supporté : '{ctype}'. Fournir un fichier CSV (text/csv).",
        )
    if not file.filename or not file.filename.lower().endswith((".csv", ".txt")):
        raise HTTPException(
            status_code=400,
            detail=f"Type de fichier non supporté : '{file.filename}'. Fournir un fichier .csv",
        )
    # Nom assaini (anti path-traversal) + lecture bornée (+1 octet pour détection 413)
    filename = safe_name(file.filename)
    max_bytes = int(os.getenv("MAX_UPLOAD_SIZE_MB", "10")) * 1024 * 1024
    content = await file.read(max_bytes + 1)
    if len(content) > max_bytes:
        raise HTTPException(status_code=413, detail="Fichier trop volumineux.")
    if not content.strip():
        raise HTTPException(status_code=400, detail="Le fichier est vide.")

    try:
        transactions = await anyio.to_thread.run_sync(parse_bank_csv, content, filename)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    if not transactions:
        raise HTTPException(status_code=422, detail="Aucune transaction exploitable trouvée.")

    return UploadCSVResponse(
        filename=filename,
        nb_transactions=len(transactions),
        total_debit=round(sum(t["debit"] for t in transactions), 2),
        total_credit=round(sum(t["credit"] for t in transactions), 2),
        solde=round(sum(t["montant"] for t in transactions), 2),
        transactions=[Transaction(**t) for t in transactions],
    )


@app.post("/api/v1/classify", tags=["classification"],
          summary="Classifie des transactions vers le PCG via le LLM local")
async def classify(request: ClassifyRequest) -> JSONResponse:
    global _last_classified
    classifier = get_classifier()
    try:
        # LLM (bloquant réseau) hors de la boucle événementielle
        results = await anyio.to_thread.run_sync(
            classifier.classify_transactions, [t.model_dump() for t in request.transactions]
        )
    except Exception as exc:
        logger.exception("Échec de la classification")
        raise HTTPException(status_code=500, detail=f"Erreur de classification : {exc}")

    _last_classified = results
    # Persistance best-effort
    try:
        company = await get_db().upsert_company(_company_info or {"name": "MA SOCIETE"})
        await get_db().save_transactions(company["id"], results)
    except Exception as exc:
        logger.warning("Persistance classification ignorée : %s", exc)

    summary = {
        "total": len(results),
        "auto_validated": sum(1 for r in results if r["statut"] == "auto_validated"),
        "needs_review": sum(1 for r in results if r["statut"] == "needs_review"),
    }
    return JSONResponse({"status": "success", "summary": summary, "results": results})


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
                "warning": (
                    "Aucune source exploitable : fournir 'source' ou des items "
                    "complets (date, libelle, debit, credit), ou appeler /classify d'abord."
                ),
            },
        )
    by_id = {int(t["id"]): t for t in source}

    to_post: list[dict] = []
    corrected = rejected = 0
    for item in request.transactions:
        tx = by_id.get(item.id)
        if tx is None or not item.validated:
            rejected += 1
            continue
        if item.compte_pcg:
            tx = {**tx, "compte_pcg": item.compte_pcg}
            corrected += 1
        to_post.append(tx)

    if not to_post:
        raise HTTPException(status_code=422, detail="Aucune transaction validée à enregistrer.")

    try:
        entries = engine.import_transactions(
            to_post, tva_included=request.tva_included, tva_rate=request.tva_rate
        )
    except Exception as exc:
        logger.exception("Échec de génération des écritures")
        raise HTTPException(status_code=500, detail=f"Erreur moteur comptable : {exc}")

    return JSONResponse({
        "status": "success",
        "entries_created": len(entries),
        "compte_corrected": corrected,
        "rejected": rejected,
        "journal_balanced": all(e.is_balanced() for e in entries),
        "total_entries_in_journal": len(engine.entries),
    })


# ---------------------------------------------------------------------------
# Balance & FEC
# ---------------------------------------------------------------------------
@app.get("/api/v1/balance", tags=["comptabilite"], summary="Balance Générale")
async def balance() -> dict:
    engine = get_engine()
    bal = engine.generate_balance()
    totals = engine.class_totals()
    return {
        "status": "success",
        "balance": bal,
        "par_classe": {k: str(v) for k, v in totals.items()},
        "nb_ecritures": len(engine.entries),
    }


@app.get("/api/v1/export/fec", tags=["export"], summary="Export FEC conforme DGFiP")
async def export_fec(
    year: str = Query(default="", description="Année de l'exercice (JJJJ)"),
    check: bool = Query(default=False, description="Inclure le rapport d'auto-contrôle en JSON"),
):
    engine = get_engine()
    if not engine.entries:
        raise HTTPException(status_code=422, detail="Aucune écriture comptable à exporter.")
    fec_text = _fec.generate(engine)
    validation = FECGenerator.validate(fec_text)
    if check:
        return {"status": "success", "validation": validation, "apercu": fec_text[:2000]}
    if not validation["ok"]:
        logger.warning("FEC auto-contrôle : %s", validation["erreurs"])
    filename = f"FEC{year}.txt" if year else "FEC.txt"
    return Response(
        content=_fec.generate_bytes(engine),          # UTF-8 AVEC BOM
        media_type="text/tab-separated-values; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ---------------------------------------------------------------------------
# Documents INPI
# ---------------------------------------------------------------------------
def _doc_response(html: str, fmt: str, basename: str) -> Response:
    if fmt.lower() == "pdf":
        try:
            pdf = html_to_pdf(html)
            return Response(
                content=pdf,
                media_type="application/pdf",
                headers={"Content-Disposition": f'inline; filename="{basename}.pdf"'},
            )
        except RuntimeError as exc:   # weasyprint absent
            logger.warning("PDF indisponible (%s) -> renvoi HTML", exc)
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


@app.get("/api/v1/documents/balance-sheet", tags=["documents"],
         summary="Bilan (HTML imprimable A4 ou PDF)")
async def document_balance_sheet(
    format: str = Query("html", pattern="^(html|pdf)$"),
) -> Response:
    bilan = generate_balance_sheet(get_engine())
    html = render_bilan(bilan, _company_info)
    return _doc_response(html, format, "bilan")


@app.get("/api/v1/documents/income-statement", tags=["documents"],
         summary="Compte de résultat + SIG (HTML A4 ou PDF)")
async def document_income_statement(
    format: str = Query("html", pattern="^(html|pdf)$"),
) -> Response:
    cr = generate_income_statement(get_engine())
    html = render_compte_resultat(cr, _company_info)
    return _doc_response(html, format, "compte_resultat")


@app.get("/api/v1/documents/pv-ag", tags=["documents"],
         summary="PV d'AG (résolutions rédigées par LLM qwen2.5:32b, fallback textes standards)")
async def document_pv_ag(
    format: str = Query("html", pattern="^(html|pdf)$"),
    use_llm: bool = Query(True, description="Rédiger via Ollama (sinon textes standards)"),
) -> Response:
    from app.services.inpi_documents import DEFAULT_FISCAL_YEAR
    bilan = generate_balance_sheet(get_engine())
    cr = generate_income_statement(get_engine())
    resolutions = None
    if use_llm:
        try:
            from app.services.llm_document_writer import LLMDocumentWriter
            writer = LLMDocumentWriter()
            resolutions = writer.write_pv_ag(_company_info, DEFAULT_FISCAL_YEAR, bilan, cr)["resolutions"]
        except Exception as exc:
            logger.warning("LLM documents indisponible (%s) -> textes standards", exc)
    html = render_pv_ag(bilan, cr, _company_info, llm_resolutions=resolutions)
    return _doc_response(html, format, "pv_ag")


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
            conf_html = LLMDocumentWriter().write_confidentiality(_company_info, DEFAULT_FISCAL_YEAR)
        except Exception as exc:
            logger.warning("LLM confidentialité indisponible (%s)", exc)
    html = render_confidentialite(_company_info, llm_html=conf_html)
    return _doc_response(html, format, "confidentialite")


@app.get("/api/v1/documents/export-pdf", tags=["documents"],
         summary="Dossier complet (bilan + CR + PV AG + confidentialité) en PDF unique")
async def documents_export_pdf(
    use_llm: bool = Query(False, description="Activer la rédaction LLM des résolutions"),
) -> Response:
    from app.services.inpi_documents import DEFAULT_FISCAL_YEAR
    engine = get_engine()
    bilan = generate_balance_sheet(engine)
    cr = generate_income_statement(engine)

    resolutions = None
    conf_text = None
    if use_llm:
        try:
            from app.services.llm_document_writer import LLMDocumentWriter
            writer = LLMDocumentWriter()
            resolutions = writer.write_pv_ag(_company_info, DEFAULT_FISCAL_YEAR, bilan, cr)["resolutions"]
            conf_text = writer.write_confidentiality(_company_info, DEFAULT_FISCAL_YEAR)
        except Exception as exc:
            logger.warning("LLM documents indisponible (%s)", exc)

    pages = [
        render_bilan(bilan, _company_info),
        render_compte_resultat(cr, _company_info),
        render_pv_ag(bilan, cr, _company_info, llm_resolutions=resolutions),
        render_confidentialite(_company_info, llm_html=conf_text),
    ]
    try:
        from weasyprint import HTML as WHTML
    except RuntimeError as exc:  # ImportError propagé par html_to_pdf
        raise HTTPException(status_code=503, detail=str(exc))
    try:
        import pypdf
        writer_pdf = pypdf.PdfWriter()
        for page_html in pages:
            reader = pypdf.PdfReader(io.BytesIO(WHTML(string=page_html).write_pdf()))
            for p in reader.pages:
                writer_pdf.add_page(p)
        buf = io.BytesIO()
        writer_pdf.write(buf)
        return Response(
            content=buf.getvalue(),
            media_type="application/pdf",
            headers={"Content-Disposition": 'inline; filename="dossier_inpi.pdf"'},
        )
    except ImportError:
        # pypdf absent : dégradation douce -> bilan seul en PDF
        logger.warning("pypdf indisponible -> export PDF partiel (bilan seul)")
        return _doc_response(pages[0], "pdf", "bilan")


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
        host=os.getenv("API_HOST", "0.0.0.0"),
        port=int(os.getenv("API_PORT", "8000")),
        reload=os.getenv("API_RELOAD", "false").lower() in ("1", "true", "yes"),
    )
