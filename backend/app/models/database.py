"""
AICOUNTING - Couche d'accès base de données (Prisma + SQLite)
==============================================================

- Client Prisma asynchrone en singleton (une seule connexion par process)
- ``init_db()`` : à appeler au startup de FastAPI
    1. applique les migrations (``prisma migrate deploy`` / ``db push`` en dev)
    2. connecte le client Prisma
- ``shutdown_db()`` : déconnexion propre au shutdown.

Variables d'environnement (backend/.env) :
    DATABASE_URL   ex: "file:./dev.db"
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import Optional

logger = logging.getLogger("aiccounting.database")

# Racine du module backend/ (dossier contenant prisma/)
BACKEND_DIR = Path(__file__).resolve().parents[2]
PRISMA_SCHEMA = BACKEND_DIR / "prisma" / "schema.prisma"

# Repli si DATABASE_URL n'est pas défini dans .env -> SQLite local
DEFAULT_DATABASE_URL = "file:./dev.db"

try:
    from prisma import Prisma  # type: ignore
except ImportError:  # pragma: no cover - dépendance installée via requirements.txt
    Prisma = None  # type: ignore[assignment]
    logger.warning("Le paquet 'prisma' n'est pas installé - mode base désactivée.")


class DatabaseError(RuntimeError):
    """Erreur d'initialisation ou d'accès à la base de données."""


# ---------------------------------------------------------------------------
# Singleton
# ---------------------------------------------------------------------------

_client: Optional["Prisma"] = None  # type: ignore[name-defined]


def get_prisma():
    """Retourne le client Prisma singleton (déconnecté tant que init_db() non appelé).

    Raises:
        DatabaseError: si le paquet ``prisma`` est indisponible.
    """
    global _client
    if Prisma is None:
        raise DatabaseError(
            "Prisma non installé. Exécutez: pip install -r requirements.txt "
            "puis `prisma generate`."
        )
    if _client is None:
        _client = Prisma()
        logger.info("Client Prisma singleton créé.")
    return _client


# ---------------------------------------------------------------------------
# Migrations
# ---------------------------------------------------------------------------


def _run_prisma_command(args: list[str]) -> bool:
    """Exécute une commande CLI prisma dans backend/. Retourne True si OK."""
    env = os.environ.copy()
    env.setdefault("DATABASE_URL", DEFAULT_DATABASE_URL)
    cmd = [sys.executable, "-m", "prisma", *args]
    logger.info("Commande DB: %s", " ".join(cmd))
    try:
        result = subprocess.run(
            cmd,
            cwd=str(BACKEND_DIR),
            env=env,
            capture_output=True,
            text=True,
            timeout=180,
        )
        if result.returncode == 0:
            logger.debug("prisma %s -> OK", " ".join(args))
            return True
        logger.error(
            "prisma %s a échoué (code %s):\nstdout: %s\nstderr: %s",
            " ".join(args), result.returncode, result.stdout[-2000:], result.stderr[-2000:],
        )
        return False
    except FileNotFoundError:
        logger.error("CLI prisma introuvable - vérifiez l'installation du paquet 'prisma'.")
        return False
    except subprocess.TimeoutExpired:
        logger.error("Timeout lors de l'exécution de: prisma %s", " ".join(args))
        return False


def ensure_migrations() -> None:
    """Applique les migrations sur la base SQLite.

    Stratégie :
      1. ``prisma migrate deploy`` si des migrations versionnées existent.
      2. Sinon (mode développement sans dossier migrations/), repli sur
         ``prisma db push`` qui synchronise le schéma avec la base.
    """
    if not PRISMA_SCHEMA.exists():
        raise DatabaseError(f"Schéma Prisma introuvable: {PRISMA_SCHEMA}")

    migrations_dir = BACKEND_DIR / "prisma" / "migrations"
    has_migrations = migrations_dir.is_dir() and any(
        p.is_dir() for p in migrations_dir.iterdir()
    )

    if has_migrations:
        logger.info("Application des migrations (prisma migrate deploy)...")
        if not _run_prisma_command(["migrate", "deploy"]):
            raise DatabaseError("`prisma migrate deploy` a échoué - voir les logs.")
    else:
        logger.warning(
            "Aucune migration versionnée trouvée (%s) - repli dev: `prisma db push`.",
            migrations_dir,
        )
        if not _run_prisma_command(["db", "push", "--skip-generate"]):
            raise DatabaseError("`prisma db push` a échoué - voir les logs.")

    logger.info("Base de données à jour.")


# ---------------------------------------------------------------------------
# Cycle de vie FastAPI
# ---------------------------------------------------------------------------


async def init_db() -> None:
    """Initialisation complète appelée au startup de FastAPI.

    - Vérifie/génère le client si nécessaire
    - Applique les migrations
    - Ouvre la connexion Prisma
    """
    if Prisma is None:
        logger.warning("init_db() ignoré : paquet 'prisma' non installé.")
        return

    # Générer le client si absent (première installation)
    client = get_prisma()

    ensure_migrations()

    if not client.is_connected():
        await client.connect()
        logger.info("Connexion Prisma établie (DATABASE_URL=%s).",
                    os.getenv("DATABASE_URL", DEFAULT_DATABASE_URL))


async def shutdown_db() -> None:
    """Fermeture propre appelée au shutdown de FastAPI."""
    global _client
    if _client is not None and Prisma is not None and _client.is_connected():
        await _client.disconnect()
        logger.info("Connexion Prisma fermée.")


# ---------------------------------------------------------------------------
# Alias de compatibilité
# ---------------------------------------------------------------------------

get_client = get_prisma
