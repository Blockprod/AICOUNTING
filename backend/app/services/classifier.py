"""
AICOUNTING - Service de classification des transactions bancaires
==================================================================
Couche métier au-dessus de LLMClient :
    - Classification transaction par transaction (avec cache pour éviter les
      doubles appels LLM sur libellés répétés — très courant dans un relevé)
    - Score de confiance : si confidence < CONFIDENCE_THRESHOLD (0.90 par défaut),
      la transaction est marquée "needs_review", sinon "auto_validated"
    - Retourne la liste complète enrichie avec le statut de validation

Variables d'environnement :
    CONFIDENCE_THRESHOLD (défaut : 0.90)
"""

from __future__ import annotations

import logging
import os
import time
from typing import Iterable, Optional

from app.llm_client import LLMClient

logger = logging.getLogger("aiccounting.classifier")


class TransactionClassifier:
    """
    Service de classification PCG.

    Usage :
        clf = TransactionClassifier()
        results = clf.classify_transactions([
            {"id": 1, "date": "2026-03-12", "libelle": "CB AMAZON MARKETPLACE",
             "debit": 59.99, "credit": 0.0, "montant": -59.99},
        ])
        # -> [{..., "compte_pcg": "607", "confidence": 0.92,
        #      "statut": "auto_validated", ...}]
    """

    def __init__(self, llm: Optional[LLMClient] = None, confidence_threshold: Optional[float] = None) -> None:
        self.llm: LLMClient = llm or LLMClient()
        self.confidence_threshold: float = float(
            confidence_threshold
            if confidence_threshold is not None
            else os.getenv("CONFIDENCE_THRESHOLD", os.getenv("PROMPT_CONFIDENCE_THRESHOLD", "0.90"))
        )
        # Cache libellé -> résultat (les relevés contiennent beaucoup de doublons)
        self._cache: dict[str, dict] = {}
        logger.info("TransactionClassifier prêt | seuil confiance = %.2f", self.confidence_threshold)

    # ------------------------------------------------------------------
    # Une seule transaction
    # ------------------------------------------------------------------
    def classify_one(self, transaction: dict) -> dict:
        """
        Classifie une transaction normalisée et retourne un dict enrichi :
            {**transaction, compte_pcg, libelle_compte, confidence, explication,
             statut, modele_utilise}
        statut ∈ {"auto_validated", "needs_review"}
        """
        libelle = str(transaction.get("libelle", "")).strip()
        clean_key = " ".join(libelle.upper().split())  # normalisation espaces/caisse

        cached = self._cache.get(clean_key)
        if cached is not None:
            logger.debug("Cache hit pour '%s'", libelle[:60])
            result = dict(cached)
        else:
            t0 = time.perf_counter()
            try:
                result = self.llm.classify_transaction(
                    libelle=libelle,
                    date=str(transaction.get("date", "")),
                    montant=float(transaction.get("montant", 0.0) or 0.0),
                    min_confidence=self.confidence_threshold,
                )
            except Exception as exc:  # double sécurité : le client ne lève normalement jamais
                logger.exception("Erreur inattendue du LLM pour '%s'", libelle[:60])
                result = {
                    "compte_pcg": "",
                    "libelle_compte": "",
                    "confidence": 0.0,
                    "explication": f"Erreur technique : {exc}",
                    "modele_utilise": "aucun",
                }
            logger.debug("Classification de '%s' en %.2fs", libelle[:60], time.perf_counter() - t0)
            self._cache[clean_key] = dict(result)

        confidence = float(result.get("confidence", 0.0))
        compte = str(result.get("compte_pcg", "")).strip()

        # Règle métier : confiance < seuil OU compte absent/ invalide -> review
        if not compte or confidence < self.confidence_threshold:
            statut = "needs_review"
        else:
            statut = "auto_validated"

        enriched = {
            **transaction,
            "compte_pcg": compte,
            "libelle_compte": result.get("libelle_compte", ""),
            "confidence": round(confidence, 3),
            "explication": result.get("explication", ""),
            "modele_utilise": result.get("modele_utilise", ""),
            "statut": statut,
        }
        logger.info(
            "Transaction #%s '%s' -> %s (conf=%.2f) [%s]",
            transaction.get("id", "?"), libelle[:50], compte or "???", confidence, statut,
        )
        return enriched

    # ------------------------------------------------------------------
    # Lot de transactions
    # ------------------------------------------------------------------
    def classify_transactions(self, transactions: Iterable[dict]) -> list[dict]:
        """
        Classifie une liste de transactions normalisées.
        Retourne la liste complète avec statut de validation pour chacune.
        Ne lève pas d'exception par transaction : un échec LLM devient un
        "needs_review" avec confidence 0.0.
        """
        tx_list = list(transactions)
        if not tx_list:
            logger.warning("classify_transactions appelé avec une liste vide")
            return []

        logger.info("Début classification de %d transaction(s)…", len(tx_list))
        t0 = time.perf_counter()
        results = [self.classify_one(tx) for tx in tx_list]

        auto = sum(1 for r in results if r["statut"] == "auto_validated")
        review = len(results) - auto
        logger.info(
            "Classification terminée en %.1fs | auto_validated=%d | needs_review=%d",
            time.perf_counter() - t0, auto, review,
        )
        return results

    # ------------------------------------------------------------------
    def stats(self) -> dict:
        """Statistiques d'usage (debugging / monitoring)."""
        return {
            "cache_size": len(self._cache),
            "confidence_threshold": self.confidence_threshold,
            "ollama_host": self.llm.host,
            "models": {"fast": self.llm.fast_model, "complex": self.llm.complex_model},
        }
