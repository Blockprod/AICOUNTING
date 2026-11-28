"""
AICOUNTING - Client LLM (Ollama) avec fallback automatique
===========================================================
Gère deux modèles Ollama :
    - MODÈLE FAST    : petit modèle rapide pour la classification courante
                       (défaut : llama3.1:8b — adapté RTX 5080 16 Go VRAM)
    - MODÈLE COMPLEX : modèle plus gros/précis utilisé en renfort quand le
                       modèle fast échoue, donne une confiance faible, ou que
                       le libellé est ambigu (défaut : mistral-nemo:12b)

Fallback automatique :
    fast -> complex -> réponse neutre "needs_review" (jamais d'exception bloquante)

Variables d'environnement (.env) :
    OLLAMA_HOST                    (défaut : http://localhost:11434)
    OLLAMA_MODEL_FAST              (défaut : mistral-nemo:12b-instruct-q8_0)
    OLLAMA_MODEL_COMPLEX           (défaut : qwen2.5:32b-instruct-q4_K_M)
    OLLAMA_MODEL_FAST_FALLBACK     (optionnel : 3e niveau si fast+complex échouent)
    OLLAMA_MODEL_COMPLEX_FALLBACK  (optionnel : 4e niveau, dernier recours)
    OLLAMA_TIMEOUT_SECONDS         (défaut : 60 secondes ; OLLAMA_TIMEOUT accepté en compat)
    OLLAMA_MAX_RETRIES             (défaut : 1 tentative par modèle)
    OLLAMA_JSON_MODE               (défaut : 1 — contrainte JSON native Ollama)
    LOG_LEVEL                      (défaut : INFO)
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time as _time  # alias module (cooldown health cache) — `time` reste utilisé pour les backoffs
from pathlib import Path
from typing import Optional

_TIME = _time  # référence explicite au module time (backoff + cooldown)

import httpx

try:  # Utilisation du SDK officiel si disponible
    import ollama as ollama_sdk
except ImportError:  # pragma: no cover
    ollama_sdk = None

# Chargement .env avant lecture de la config
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent  # .../backend
for env_candidate in (BASE_DIR / ".env", BASE_DIR.parent / ".env"):
    if env_candidate.exists():
        load_dotenv(env_candidate)

logger = logging.getLogger("aiccounting.llm")

# ---------------------------------------------------------------------------
# RGPD : les logs ne doivent JAMAIS contenir de libellés bancaires / prompts /
# réponses LLM en clair. On ne logue que des hashs SHA-256 tronqués (8 hex).
# ---------------------------------------------------------------------------
def _anonymize(text: str) -> str:
    """Retourne un identifiant anonymisé (hash SHA-256 tronqué) d'un texte sensible."""
    if not text:
        return ""
    return hashlib.sha256(str(text).encode()).hexdigest()[:8]


# ---------------------------------------------------------------------------
# Cache de santé par modèle (cooldown) : après un échec définitif, on évite de
# retenter le même modèle pendant _HEALTH_TTL secondes (modèle mort / en cours
# de chargement GPU => blocage inutile).
# ---------------------------------------------------------------------------
_health_cache: dict[str, float] = {}
_HEALTH_TTL = 30.0  # secondes de cooldown après échec

# ---------------------------------------------------------------------------
# Types
# ---------------------------------------------------------------------------
ClassificationResult = dict  # {compte_pcg: str, confidence: float, explication: str}


def _empty_result(reason: str) -> ClassificationResult:
    """Résultat neutre when the LLM cannot classify."""
    return {
        "compte_pcg": "",
        "libelle_compte": "",
        "confidence": 0.0,
        "explication": f"Non classifié automatiquement : {reason}",
    }


class LLMClient:
    """
    Client Ollama multi-modèles avec stratégie de fallback.

    Usage :
        client = LLMClient()
        result = client.classify_transaction("CB AMAZON MARKETPLACE 12/03")
        # -> {"compte_pcg": "607", "confidence": 0.92, "explication": "..."}
    """

    def __init__(
        self,
        host: Optional[str] = None,
        fast_model: Optional[str] = None,
        complex_model: Optional[str] = None,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
    ) -> None:
        self.host: str = (host or os.getenv("OLLAMA_HOST", "http://localhost:11434")).rstrip("/")
        self.fast_model: str = fast_model or os.getenv("OLLAMA_MODEL_FAST", "mistral-nemo:12b-instruct-q8_0")
        self.complex_model: str = complex_model or os.getenv("OLLAMA_MODEL_COMPLEX", "qwen2.5:32b-instruct-q4_K_M")
        # Chaîne de fallback additionnelle (variables .env optionnelles)
        self.fallback_chain: list[str] = [
            m.strip()
            for m in (
                os.getenv("OLLAMA_MODEL_FAST_FALLBACK", ""),
                os.getenv("OLLAMA_MODEL_COMPLEX_FALLBACK", ""),
            )
            if m.strip() and m.strip() not in (self.fast_model, self.complex_model)
        ]
        self.timeout: float = float(
            timeout
            if timeout is not None
            else os.getenv("OLLAMA_TIMEOUT_SECONDS", os.getenv("OLLAMA_TIMEOUT", "60"))
        )
        # Nombre de tentatives par modèle (défaut 1 : le budget temps global est
        # borné ; les modèles morts sont mis en cooldown via _health_cache).
        self.max_retries: int = int(
            max_retries if max_retries is not None else os.getenv("OLLAMA_MAX_RETRIES", "1")
        )
        # Mode JSON natif Ollama (désactivable via .env si un modèle le gère mal)
        self.use_json_mode: bool = os.getenv("OLLAMA_JSON_MODE", "1").strip().lower() not in ("0", "false", "no")

        # Import local pour éviter circularité (prompts n'importe pas ce module)
        from app.prompts import SYSTEM_PROMPT_CLASSIFY, build_user_prompt

        self._system_prompt = SYSTEM_PROMPT_CLASSIFY
        self._build_user_prompt = build_user_prompt

        # Client HTTP réutilisable (fallback si SDK indisponible)
        self._http = httpx.Client(base_url=self.host, timeout=self.timeout)

        logger.info(
            "LLMClient initialisé | host=%s | fast=%s | complex=%s | timeout=%ss | retries=%d",
            self.host, self.fast_model, self.complex_model, self.timeout, self.max_retries,
        )

    # ------------------------------------------------------------------
    # Santé / utilitaires
    # ------------------------------------------------------------------
    def health_check(self) -> bool:
        """Vérifie qu'Ollama répond (/api/tags)."""
        try:
            resp = self._http.get("/api/tags", timeout=5.0)
            ok = resp.status_code == 200
            logger.debug("Health check Ollama : %s (modèles installés : %d)",
                         "OK" if ok else f"HTTP {resp.status_code}",
                         len(resp.json().get("models", [])) if ok else 0)
            return ok
        except Exception as exc:
            logger.warning("Ollama injoignable (%s) : %s", self.host, exc)
            return False

    @staticmethod
    def _extract_json(text: str) -> Optional[dict]:
        """
        Extrait le premier objet JSON d'une réponse LLM, même mal formatée
        (balises ```json, texte autour, etc.).
        """
        if not text:
            return None
        # 1) tentative directe
        try:
            return json.loads(text)
        except (json.JSONDecodeError, TypeError):
            pass
        # 2) bloc markdown ```json ... ```
        m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
        if m:
            try:
                return json.loads(m.group(1))
            except json.JSONDecodeError:
                pass
        # 3) premier {...} équilibré grossier
        m = re.search(r"\{[^{}]*\}", text, re.DOTALL)
        if m:
            try:
                return json.loads(m.group(0))
            except json.JSONDecodeError:
                pass
        logger.debug("Extraction JSON échouée (hash=%s, len=%d)", _anonymize(text), len(text))
        return None

    @staticmethod
    def _sanitize_result(data: dict) -> ClassificationResult:
        """Valide/normalise la sortie du LLM au schéma attendu.

        PCG : comptes de 2 à 8 chiffres autorisés (ex: 44566 sous-compte TVA).
        Un numéro de plus de 6 caractères est considéré comme invalide :
        résultat vide retourné pour forcer le fallback / needs_review.
        """
        compte = str(data.get("compte_pcg", "") or data.get("compte", "")).strip()
        # Nettoyage : "Compte 607", "607 - ...", "PCG 6061"
        # PCG : comptes de 2 à 8 chiffres autorisés (ex: 44566 sous-compte TVA)
        m = re.search(r"\d{2,8}", compte)
        if m and len(m.group()) > 6:
            # Compte trop long => pollution probable du texte LLM : fallback forcé
            logger.warning("Compte LLM trop long (hash=%s) — fallback forcé",
                           hashlib.sha256(compte.encode()).hexdigest()[:8])
            return {"compte": "", "compte_pcg": "", "confidence": 0.0,
                    "explication": "Compte invalide (trop long)"}
        compte_clean = m.group(0) if (compte and m) else ("" if not compte else compte)

        try:
            conf = float(data.get("confidence", 0.0))
        except (TypeError, ValueError):
            conf = 0.0
        conf = max(0.0, min(1.0, conf))

        if not compte_clean:
            conf = 0.0

        # Double clé : "compte_pcg" (schéma interne/classifier) + "compte"
        # (alias sortant du LLM) pour compatibilité des deux conventions.
        return {
            "compte": compte_clean,
            "compte_pcg": compte_clean,
            "libelle_compte": str(data.get("libelle_compte", "")).strip(),
            "confidence": round(conf, 3),
            "explication": str(data.get("explication", "")).strip() or "Aucune explication fournie.",
        }

    # ------------------------------------------------------------------
    # Appel modèle (SDK prioritaire, HTTP en secours) + retries
    # ------------------------------------------------------------------
    def _ask_model(self, model: str, user_prompt: str) -> Optional[dict]:
        """
        Interroge un modèle précis avec retry exponentiel backoff.

        Robustesse :
            - Cooldown (cache de santé module) : un modèle en échec récent est
              ignoré pendant _HEALTH_TTL secondes (évite de retenter un modèle
              mort / en chargement GPU).
            - Timeout explicite sur le client Ollama SDK (self.timeout, défaut 60s).
            - Backoff borné à 5s max par sommeil.
            - RGPD : aucun libellé/prompt/réponse en clair dans les logs (hash).

        Retourne le dict JSON parsé ou None en cas d'échec définitif.
        """
        # --- Cooldown : modèle récemment en échec => skip (P1 cache health) ---
        last_fail = _health_cache.get(model, 0)
        if _TIME.time() - last_fail < _HEALTH_TTL:
            logger.debug("Modèle %s en cooldown (échec récent) — skip", model)
            return None

        last_error: Optional[str] = None
        for attempt in range(1, self.max_retries + 1):
            t0 = _TIME.perf_counter()
            try:
                raw: str
                if ollama_sdk is not None:
                    # Client instancié explicitement avec timeout (P1 #9) :
                    # un modèle en cours de chargement GPU ne peut plus bloquer
                    # indéfiniment.
                    client = ollama_sdk.Client(host=self.host, timeout=self.timeout)
                    resp = client.chat(
                        model=model,
                        messages=[
                            {"role": "system", "content": self._system_prompt},
                            {"role": "user", "content": user_prompt},
                        ],
                        format="json" if self.use_json_mode else None,
                        options={
                            "temperature": 0.1,      # quasi-déterministe
                            "num_ctx": 8192,
                        },
                    )
                    raw = resp["message"]["content"]
                else:  # fallback API REST (httpx : timeout porté par self._http)
                    r = self._http.post(
                        "/api/chat",
                        json={
                            "model": model,
                            "messages": [
                                {"role": "system", "content": self._system_prompt},
                                {"role": "user", "content": user_prompt},
                            ],
                            "stream": False,
                            "format": "json" if self.use_json_mode else None,
                            "options": {"temperature": 0.1, "num_ctx": 8192},
                        },
                    )
                    r.raise_for_status()
                    raw = r.json()["message"]["content"]

                elapsed = _TIME.perf_counter() - t0
                data = self._extract_json(raw)
                if data is None:
                    raise ValueError(f"Réponse non-JSON du modèle (prompt_hash={_anonymize(user_prompt)})")
                # RGPD : on logue un hash de la réponse, jamais son contenu.
                logger.debug("Modèle %s : réponse en %.2fs (hash=%s)",
                             model, elapsed, _anonymize(raw))
                return data

            except Exception as exc:
                last_error = str(exc)
                wait = min(0.5 * (2 ** (attempt - 1)), 5.0)  # backoff borné à 5s
                logger.warning(
                    "Échec modèle %s (tentative %d/%d, prompt_hash=%s) : %s — nouvelle tentative dans %.1fs",
                    model, attempt, self.max_retries, _anonymize(user_prompt), last_error, wait,
                )
                _TIME.sleep(wait)

        # Échec définitif : cooldown du modèle pour les appels suivants (P1)
        _health_cache[model] = _TIME.time()
        logger.error("Modèle %s indisponible après %d tentatives : %s", model, self.max_retries, last_error)
        return None

    # ------------------------------------------------------------------
    # Méthode publique principale
    # ------------------------------------------------------------------
    def classify_transaction(
        self,
        libelle: str,
        date: str = "",
        montant: float = 0.0,
        min_confidence: float = 0.0,
    ) -> ClassificationResult:
        """
        Classifie un libellé bancaire vers un compte PCG.

        Stratégie de fallback :
            1. Modèle FAST.
            2. Si échec technique OU confiance < min_confidence OU compte vide :
               réessai avec le modèle COMPLEX (résultat retenu si meilleur).
            3. Si les deux échouent : résultat neutre (confidence 0.0) marqué
               à revoir par le service classifier — jamais d'exception.

        Retourne : {"compte_pcg": str, "confidence": float, "explication": str, ...}
        """
        if not libelle or not str(libelle).strip():
            logger.warning("Libellé vide transmis à classify_transaction")
            return _empty_result("libellé vide")

        user_prompt = self._build_user_prompt(str(libelle), date=date, montant=float(montant or 0.0))

        # --- Étape 1 : modèle rapide --------------------------------------
        best: Optional[ClassificationResult] = None
        used_model = self.fast_model
        data = self._ask_model(self.fast_model, user_prompt)
        if data is not None:
            best = self._sanitize_result(data)
            logger.info(  # RGPD : libellé bancaire jamais logué en clair (hash uniquement)
                "[fast:%s] libelle_hash=%s -> compte=%s conf=%.2f",
                self.fast_model, _anonymize(libelle), best["compte_pcg"], best["confidence"],
            )

        needs_complex = best is None or best["confidence"] < max(min_confidence, 0.75) or not best["compte_pcg"]

        # --- Étape 2 : fallback modèle complexe ----------------------------
        if needs_complex:
            logger.info("Fallback vers le modèle complexe '%s' (fast insuffisant/échoué)", self.complex_model)
            data_c = self._ask_model(self.complex_model, user_prompt)
            if data_c is not None:
                complex_res = self._sanitize_result(data_c)
                logger.info(  # RGPD : libellé bancaire jamais logué en clair (hash uniquement)
                    "[complex:%s] libelle_hash=%s -> compte=%s conf=%.2f",
                    self.complex_model, _anonymize(libelle), complex_res["compte_pcg"], complex_res["confidence"],
                )
                if best is None or complex_res["confidence"] > best["confidence"]:
                    best = complex_res
                    used_model = self.complex_model

        # --- Étape 3 : chaîne de fallback supplémentaire (modèles .env) ------
        if best is None or not best.get("compte_pcg"):
            for fb_model in self.fallback_chain:
                logger.info("Fallback niveau 3+ vers '%s'", fb_model)
                data_fb = self._ask_model(fb_model, user_prompt)
                if data_fb is not None:
                    fb_res = self._sanitize_result(data_fb)
                    if fb_res["compte_pcg"] and (best is None or fb_res["confidence"] > best["confidence"]):
                        best = fb_res
                        used_model = fb_model
                        break

        # --- Étape 4 : aucun modèle exploitable ------------------------------
        if best is None:
            logger.error("Tous les modèles ont échoué pour libelle_hash=%s", _anonymize(libelle))
            return _empty_result("modèles LLM indisponibles")

        best["modele_utilise"] = used_model
        return best

    # ------------------------------------------------------------------
    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "LLMClient":
        return self

    def __exit__(self, *exc) -> None:  # noqa: ANN002
        self.close()
