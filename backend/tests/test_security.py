"""
Sécurité et robustesse (phase 3 du plan post-audit)
===================================================
S3.1 : écoute locale par défaut, /health sans chemin de fichier.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

from app.models.database import DatabaseService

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
