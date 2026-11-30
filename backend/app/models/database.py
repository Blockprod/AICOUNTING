"""
AICOUNTING - Couche base de données (Prisma + SQLite)
=====================================================
Client Prisma asynchrone en SINGLETON, initialisé au startup FastAPI.

Fonctionnement robuste en 2 niveaux :
    1. Si le client Prisma généré (`prisma generate`) est disponible et que la
       variable DATABASE_URL pointe vers une SQLite existante -> utilisation.
    2. Sinon (dev sans codegen, CI), un fallback aiosqlite crée le même schéma
       en SQL brut — l'API reste fonctionnelle de bout en bout.

⚠️ IDENTIFIANTS TOUJOURS QUOTÉS ("Transaction", "JournalEntry", …) :
   TRANSACTION est un MOT RÉSERVÉ SQLite (`BEGIN TRANSACTION`). Sans guillemets
   doubles, `CREATE TABLE Transaction …` lève « near "Transaction": syntax
   error » et la persistance est silencieusement désactivée → écritures perdues
   au redémarrage (inacceptable : conservation légale 10 ans, art. L.123-22
   du Code de commerce). Tous les DDL/DML de ce module citent donc les tables
   entre guillemets doubles.

Montants : stockés en REAL pour rester miroir du schéma Prisma (Float), mais
toujours convertis en chaînes Decimal canoniques ("123.45", ROUND_HALF_UP au
centime) par load_entries() — jamais de float exposé au moteur comptable.

Usage (FastAPI) :
    from app.models.database import init_db, close_db, get_db
    lifespan FastAPI : await init_db() au démarrage, await close_db() à l'arrêt
    (voir app.main._lifespan)
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger("aiccounting.db")

BASE_DIR = Path(__file__).resolve().parent.parent.parent   # .../backend
SCHEMA_PATH = BASE_DIR / "prisma" / "schema.prisma"

DEFAULT_DB_PATH = BASE_DIR / "dev.db"


def database_url() -> str:
    """Résout DATABASE_URL (.env) -> file:.../dev.db par défaut."""
    url = os.getenv("DATABASE_URL", "").strip()
    if not url:
        url = f"file:{DEFAULT_DB_PATH}"
    return url


def _sqlite_file(url: str) -> Path:
    """file:./relative ou file:/abs/path -> Path absolu."""
    raw = url[len("file:"):] if url.startswith("file:") else url
    raw = raw.split("?")[0]
    p = Path(raw)
    if not p.is_absolute():
        p = (BASE_DIR / p).resolve()
    return p


# ---------------------------------------------------------------------------
# Schéma SQL de secours (miroir exact de prisma/schema.prisma)
# ---------------------------------------------------------------------------
# ⚠️ TOUS les noms de tables sont entre guillemets doubles : "Transaction" est
# un mot réservé SQLite (BEGIN TRANSACTION) — non quoté, le DDL échoue avec
# « near "Transaction": syntax error ». Cohérence imposée sur toutes les
# tables (Company, FiscalYear, JournalEntry, EntryLine, Account) + index + FK.
SQL_SCHEMA = """
CREATE TABLE IF NOT EXISTS "Company" (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    legalForm TEXT NOT NULL DEFAULT 'SAS',
    capital REAL NOT NULL DEFAULT 0,
    address TEXT, city TEXT, rcs TEXT, siret TEXT, vatNumber TEXT, manager TEXT,
    createdAt TEXT NOT NULL DEFAULT (datetime('now')),
    updatedAt TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS "FiscalYear" (
    id TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    startDate TEXT NOT NULL,
    endDate TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    companyId TEXT NOT NULL REFERENCES "Company"(id) ON DELETE CASCADE
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_fy ON "FiscalYear"(companyId, startDate, endDate);
CREATE TABLE IF NOT EXISTS "JournalEntry" (
    id TEXT PRIMARY KEY,
    numero INTEGER NOT NULL,
    journalCode TEXT NOT NULL DEFAULT 'AC',
    date TEXT NOT NULL,
    piece TEXT NOT NULL,
    libelle TEXT NOT NULL,
    totalDebit REAL NOT NULL,
    totalCredit REAL NOT NULL,
    balanced INTEGER NOT NULL DEFAULT 1,
    companyId TEXT NOT NULL REFERENCES "Company"(id) ON DELETE CASCADE,
    fiscalYearId TEXT REFERENCES "FiscalYear"(id),
    createdAt TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_entry ON "JournalEntry"(companyId, journalCode, numero);
CREATE TABLE IF NOT EXISTS "EntryLine" (
    id TEXT PRIMARY KEY,
    entryId TEXT NOT NULL REFERENCES "JournalEntry"(id) ON DELETE CASCADE,
    compte TEXT NOT NULL,
    libelle TEXT NOT NULL,
    sens TEXT NOT NULL CHECK (sens IN ('D','C')),
    montant REAL NOT NULL CHECK (montant >= 0)
);
CREATE INDEX IF NOT EXISTS ix_line_entry ON "EntryLine"(entryId);
CREATE INDEX IF NOT EXISTS ix_line_compte ON "EntryLine"(compte);
CREATE TABLE IF NOT EXISTS "Transaction" (
    id TEXT PRIMARY KEY,
    companyId TEXT NOT NULL REFERENCES "Company"(id) ON DELETE CASCADE,
    fiscalYearId TEXT REFERENCES "FiscalYear"(id),
    date TEXT NOT NULL,
    libelle TEXT NOT NULL,
    debit REAL NOT NULL DEFAULT 0,
    credit REAL NOT NULL DEFAULT 0,
    amount REAL NOT NULL DEFAULT 0,
    comptePcg TEXT, libelleCompte TEXT, confidence REAL, explication TEXT,
    statut TEXT NOT NULL DEFAULT 'pending',
    modeleUtilise TEXT,
    importedAt TEXT NOT NULL DEFAULT (datetime('now')),
    validatedAt TEXT, entryId TEXT REFERENCES "JournalEntry"(id)
);
CREATE INDEX IF NOT EXISTS ix_tx_company ON "Transaction"(companyId, date);
CREATE INDEX IF NOT EXISTS ix_tx_statut ON "Transaction"(statut);
CREATE TABLE IF NOT EXISTS "Account" (
    id TEXT PRIMARY KEY,
    companyId TEXT NOT NULL REFERENCES "Company"(id) ON DELETE CASCADE,
    number TEXT NOT NULL,
    label TEXT NOT NULL,
    pcgClass INTEGER NOT NULL,
    nature TEXT NOT NULL DEFAULT 'charge',
    isActive INTEGER NOT NULL DEFAULT 1
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_account ON "Account"(companyId, number);
"""


def parse_capital(value: Any) -> Decimal:
    """Capital social saisi librement -> Decimal.

    Accepte les formats courants : « 1000 », « 1 000.00 », « 1 000,00 »,
    « 10 000 € », « 1.000,50 ». Vide ou None -> 0. Lève ValueError pour une
    valeur non numérique (ex. « mille »), à refuser explicitement par l'API.
    Le séparateur décimal est le DERNIER « . » ou « , » ; l'autre éventuel
    est un séparateur de milliers.
    """
    if value is None:
        return Decimal("0")
    if isinstance(value, (int, float, Decimal)):
        return Decimal(str(value))
    s = str(value).strip()
    for ch in (" ", " ", " ", "€", "EUR", "eur"):
        s = s.replace(ch, "")
    if not s:
        return Decimal("0")
    last = max(s.rfind("."), s.rfind(","))
    if last != -1:
        s = s[:last].replace(".", "").replace(",", "") + "." + s[last + 1:]
    try:
        d = Decimal(s)
    except ArithmeticError as exc:
        raise ValueError(f"Capital non numérique : {value!r}") from exc
    if not d.is_finite() or d < 0:
        raise ValueError(f"Capital invalide : {value!r}")
    return d


def _dec(value: Any) -> str:
    """Montant SQLite (REAL/int/str/None) -> chaîne Decimal canonique "123.45".

    Conversion via Decimal(str(v)) puis quantize ROUND_HALF_UP au centime :
    jamais de float exposé au moteur comptable (précision légale).
    """
    if value is None or value == "":
        return "0.00"
    return str(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


class DatabaseService:
    """
    Singleton d'accès aux données.
    - `self.prisma` : client Prisma si généré/disponible, sinon None.
    - Toujours utiliser les helpers SQL fallback via `self.conn()` pour les
      opérations critiques quand Prisma n'est pas initialisé.
    """

    _instance: Optional["DatabaseService"] = None
    _lock = asyncio.Lock()

    def __new__(cls) -> "DatabaseService":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self) -> None:
        if self._initialized:
            return
        self._initialized = True
        self.url: str = database_url()
        self.path: Path = _sqlite_file(self.url)
        self.prisma: Any = None          # Prisma client (si dispo)
        self._aiosqlite = None           # connexion fallback
        self.mode: str = "uninitialized"

    # ------------------------------------------------------------------
    async def connect(self) -> None:
        """Connexion + création du schéma (idempotent)."""
        if self.mode != "uninitialized":
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)

        # --- Tentative Prisma -----------------------------------------
        try:
            from prisma import Prisma  # type: ignore
            self.prisma = Prisma(log="warning")
            await self.prisma.connect()
            self.mode = "prisma"
            logger.info("Base Prisma connectée (%s)", self.url)
        except Exception as exc:
            logger.warning(
                "Client Prisma indisponible (%s) — activation du fallback aiosqlite. "
                "Pour activer Prisma : pip install prisma && prisma generate", exc,
            )
            self.prisma = None

        # --- Fallback aiosqlite (toujours, pour garantir le schéma) ----
        import aiosqlite
        self._aiosqlite = await aiosqlite.connect(str(self.path))
        self._aiosqlite.row_factory = aiosqlite.Row
        await self._aiosqlite.executescript(SQL_SCHEMA)
        await self._aiosqlite.commit()
        if self.mode == "uninitialized":
            self.mode = "aiosqlite"
        logger.info("Schéma SQLite vérifié/créé : %s (mode=%s)", self.path, self.mode)

    async def disconnect(self) -> None:
        if self.prisma is not None:
            try:
                await self.prisma.disconnect()
            except Exception:
                pass
        if self._aiosqlite is not None:
            await self._aiosqlite.close()
            self._aiosqlite = None
        self.mode = "uninitialized"
        logger.info("Base de données fermée")

    # ------------------------------------------------------------------
    # Helpers SQL légers (fonctionnent dans les deux modes)
    # ------------------------------------------------------------------
    async def fetch_all(self, sql: str, params: tuple = ()) -> list[dict]:
        assert self._aiosqlite is not None, "DatabaseService.connect() non appelé"
        async with self._aiosqlite.execute(sql, params) as cur:
            rows = await cur.fetchall()
            return [dict(r) for r in rows]

    async def execute(self, sql: str, params: tuple = ()) -> None:
        assert self._aiosqlite is not None, "DatabaseService.connect() non appelé"
        await self._aiosqlite.execute(sql, params)
        await self._aiosqlite.commit()

    # ------------------------------------------------------------------
    # Opérations métier (identifiants de tables TOUJOURS quotés "...")
    # ------------------------------------------------------------------
    # ------------------------------------------------------------------
    # Société : modèle MONO-SOCIÉTÉ (décision D13). Une seule société
    # « active » (la plus récemment mise à jour) porte le journal. Renommer
    # la société la MET À JOUR au lieu d'en créer une nouvelle : l'ancien
    # comportement (une société par nom) dupliquait le journal sous une 2e
    # société après un redémarrage.
    # ------------------------------------------------------------------
    async def get_active_company(self) -> Optional[dict]:
        rows = await self.fetch_all(
            'SELECT * FROM "Company" ORDER BY updatedAt DESC, createdAt DESC, rowid DESC LIMIT 1')
        return rows[0] if rows else None

    async def count_companies(self) -> int:
        rows = await self.fetch_all('SELECT COUNT(*) AS n FROM "Company"')
        return int(rows[0]["n"]) if rows else 0

    @staticmethod
    def _company_params(data: dict) -> tuple:
        return (data["name"], data.get("legal_form", "SAS"),
                float(parse_capital(data.get("capital", 0))),
                data.get("address"), data.get("city"), data.get("rcs"), data.get("siret"),
                data.get("vat_number"), data.get("manager"))

    async def upsert_company(self, data: dict) -> dict:
        """Met à jour la société active avec `data`, ou la crée s'il n'y en a pas."""
        active = await self.get_active_company()
        if active is not None:
            await self.execute(
                '''UPDATE "Company" SET name=?, legalForm=?, capital=?, address=?, city=?,
                       rcs=?, siret=?, vatNumber=?, manager=?, updatedAt=datetime('now')
                   WHERE id=?''',
                (*self._company_params(data), active["id"]),
            )
            logger.info("Société active mise à jour : %s", data["name"])
            return {**data, "id": active["id"]}
        import uuid
        cid = data.get("id") or uuid.uuid4().hex
        await self.execute(
            '''INSERT INTO "Company" (id,name,legalForm,capital,address,city,rcs,siret,vatNumber,manager)
               VALUES (?,?,?,?,?,?,?,?,?,?)''',
            (cid, *self._company_params(data)),
        )
        logger.info("Société créée : %s", data["name"])
        return {**data, "id": cid}

    async def ensure_company(self, default: dict) -> dict:
        """Retourne la société active SANS la modifier ; la crée depuis
        `default` seulement s'il n'en existe aucune."""
        active = await self.get_active_company()
        if active is not None:
            return active
        return await self.upsert_company(default)

    async def save_transactions(self, company_id: str, transactions: list[dict]) -> int:
        """Persiste des transactions classifiées ; retourne le nombre inséré."""
        import uuid
        n = 0
        for t in transactions:
            await self.execute(
                '''INSERT OR REPLACE INTO "Transaction"
                   (id,companyId,date,libelle,debit,credit,amount,comptePcg,
                    libelleCompte,confidence,explication,statut,modeleUtilise)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                (uuid.uuid4().hex, company_id, str(t.get("date")), str(t.get("libelle", ""))[:500],
                 float(t.get("debit", 0)), float(t.get("credit", 0)), float(t.get("montant", 0)),
                 t.get("compte_pcg"), t.get("libelle_compte"), t.get("confidence"),
                 t.get("explication"), t.get("statut", "pending"), t.get("modele_utilise")),
            )
            n += 1
        logger.info("%d transaction(s) persistée(s) (company=%s)", n, company_id)
        return n

    async def save_journal_entries(self, entries: list, company_id: str = "default") -> int:
        """Persiste les écritures du moteur (JournalEntry + EntryLine).

        Idempotent (INSERT OR REPLACE) : peut être rappelé à chaque validation.
        `entries` : objets JournalEntry du moteur comptable (attributs numero,
        date, piece, libelle, lines[l.compte,libelle,montant Decimal,sens]).
        Retourne le nombre d'écritures écrites.
        """
        for e in entries:
            await self.execute(
                '''INSERT OR REPLACE INTO "JournalEntry"
                   (id,numero,journalCode,date,piece,libelle,totalDebit,totalCredit,
                    balanced,companyId)
                   VALUES (?,?,?,?,?,?,?,?,?,?)''',
                (f"JE-{company_id}-{e.numero}", int(e.numero), "AC",
                 str(e.date), str(e.piece), str(e.libelle)[:500],
                 float(e.total_debit), float(e.total_credit),
                 1 if e.is_balanced() else 0, company_id),
            )
            for i, l in enumerate(e.lines):
                await self.execute(
                    '''INSERT OR REPLACE INTO "EntryLine" (id,entryId,compte,libelle,sens,montant)
                       VALUES (?,?,?,?,?,?)''',
                    (f"EL-{company_id}-{e.numero}-{i}", f"JE-{company_id}-{e.numero}",
                     str(l.compte), str(l.libelle)[:500], str(l.sens), float(l.montant)),
                )
        logger.info("%d écriture(s) du journal persistée(s) (company=%s)",
                    len(entries), company_id)
        return len(entries)

    async def load_entries(self, company_id: Optional[str] = None) -> list[dict]:
        """Charge les écritures (de `company_id` si fourni, sinon toutes) avec
        leurs lignes pour réhydrater le moteur.

        Retourne une liste de dicts :
            {numero, date, piece, libelle, total_debit, total_credit,
             lines: [{compte, libelle, sens, montant}, ...]}
        Les montants sont des chaînes Decimal canoniques ("123.45") — jamais
        de float — et les dates des chaînes ISO (YYYY-MM-DD).
        """
        if company_id is not None:
            entries = await self.fetch_all(
                'SELECT * FROM "JournalEntry" WHERE companyId = ? ORDER BY numero, id',
                (company_id,))
        else:
            entries = await self.fetch_all(
                'SELECT * FROM "JournalEntry" ORDER BY numero, id')
        if not entries:
            return []
        lines = await self.fetch_all(
            'SELECT * FROM "EntryLine" ORDER BY entryId, id')
        by_entry: dict[str, list[dict]] = {}
        for l in lines:
            by_entry.setdefault(l["entryId"], []).append({
                "compte": str(l["compte"]),
                "libelle": str(l["libelle"] or ""),
                "sens": str(l["sens"]),
                "montant": _dec(l["montant"]),
            })
        out: list[dict] = []
        for e in entries:
            out.append({
                "numero": int(e["numero"]),
                "date": str(e["date"])[:10],          # ISO YYYY-MM-DD
                "piece": str(e["piece"]),
                "libelle": str(e["libelle"]),
                "total_debit": _dec(e["totalDebit"]),
                "total_credit": _dec(e["totalCredit"]),
                "lines": by_entry.get(e["id"], []),
            })
        logger.info("%d écriture(s) chargée(s) depuis la base", len(out))
        return out

    async def validate_transaction(self, tx_id: str, compte_pcg: Optional[str] = None) -> bool:
        """Marque une transaction comme validée (manuellement ou auto)."""
        rows = await self.fetch_all('SELECT * FROM "Transaction" WHERE id = ?', (tx_id,))
        if not rows:
            return False
        compte = compte_pcg or rows[0].get("comptePcg")
        await self.execute(
            '''UPDATE "Transaction"
               SET statut='validated', validatedAt=datetime('now'), comptePcg=?
               WHERE id=?''',
            (compte, tx_id),
        )
        return True

    async def list_transactions(self, company_id: str, statut: Optional[str] = None) -> list[dict]:
        if statut:
            return await self.fetch_all(
                'SELECT * FROM "Transaction" WHERE companyId=? AND statut=? ORDER BY date',
                (company_id, statut),
            )
        return await self.fetch_all(
            'SELECT * FROM "Transaction" WHERE companyId=? ORDER BY date', (company_id,)
        )

    async def health(self) -> dict:
        ok = self._aiosqlite is not None
        tables = []
        if ok:
            tables = [r["name"] for r in await self.fetch_all(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        # Pas de chemin de fichier : /health est public (sans jeton) et ne doit
        # pas révéler l'emplacement de la base sur le disque.
        return {"connected": ok, "mode": self.mode,
                "tables": tables, "prisma_available": self.prisma is not None}


# ---------------------------------------------------------------------------
# API module
# ---------------------------------------------------------------------------
def get_db() -> DatabaseService:
    """Accesseur singleton (DI FastAPI friendly)."""
    return DatabaseService()


async def init_db() -> DatabaseService:
    """À appeler au startup FastAPI : connexion + migration du schéma."""
    db = get_db()
    await db.connect()
    return db


async def close_db() -> None:
    """À appeler au shutdown FastAPI."""
    await get_db().disconnect()


def schema_tables_from_prisma() -> list[str]:
    """Lit prisma/schema.prisma et retourne les noms de modèles (contrôle cohérence)."""
    if not SCHEMA_PATH.exists():
        return []
    return re.findall(r"^model\s+(\w+)\s*\{", SCHEMA_PATH.read_text(encoding="utf-8"), re.M)
