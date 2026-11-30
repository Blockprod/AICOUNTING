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

import hashlib
import logging
import os
import re
import time
from typing import Callable, Iterable, Optional

from app.llm_client import LLMClient

logger = logging.getLogger("aiccounting.classifier")

# ---------------------------------------------------------------------------
# Libellés de comptes PCG connus (pour le champ "libelle_compte")
# ---------------------------------------------------------------------------
COMPTE_LIBELLES: dict[str, str] = {
    "607": "Achats de marchandises",
    "606": "Achats non stockés de matières et fournitures",
    "6061": "Fournitures non stockables - Eau et énergie",
    "431": "Sécurité sociale",
    "707": "Ventes de marchandises",
    "706": "Prestations de services",
    "626": "Frais postaux et frais de télécommunications",
    "625": "Déplacements, missions et réceptions",
    "616": "Primes d'assurance",
    "622": "Honoraires",
    "627": "Services bancaires et assimilés",
    "661": "Charges d'intérêts sur emprunts et dettes",
    "421": "Personnel - Rémunérations dues",
    "619": "Location de courtage - Autres frais divers de gestion",
    "613": "Locations de constructions (loyer, bail)",
    "635": "Autres impôts et taxes (CFE, taxes diverses)",
    "651": "Redevances pour concessions, brevets, licences (SAAS, cloud)",
    "108": "Compte de l'exploitant (apports en capital)",
    "512": "Banque",
}

# ---------------------------------------------------------------------------
# Règles déterministes par mots-clés (fallback sans LLM / Ollama).
# Chaque entrée : (motif regex insensible à la casse, compte PCG, confiance).
# Les motifs sont testés dans l'ordre : les plus spécifiques d'abord.
# ---------------------------------------------------------------------------
# Ordre = priorité : les motifs les plus spécifiques d'abord.
# Les ajouts « confiance 0.95 » sont placés AVANT les règles génériques
# équivalentes pour éviter tout chevauchement parasite :
#   - frais bancaires / abonnements Revolut avant TENUE DE COMPTE (627) ;
#   - SAAS / cloud avant l'ancien 651 implicite ;
#   - CAGNOTTE / PRESTATION / REÇUS clients avant _PRODUIT ;
#   - apports exploitant (classe 1) avant toute règle de charge ;
#   - FNAC / DARTY / BOULANGER / matériel informatique (607 débit uniquement)
#     avant la règle marchandise générale ;
#   - honoraires élargis (INPI, greffe, avocat) après EXPERTISE COMPTABLE ;
#   - télécom opérateurs avant LA POSTE/COLISSIMO (626) ;
#   - SNCF/TGV/DÉPLACEMENT avant MOBILE (chevauchement RATP/FLUXMOBILE).
KEYWORD_RULES: list[tuple[str, str, float]] = [
    # --- Frais bancaires & services Revolut (avant AGIOS/TENUE DE COMPTE) ---
    (r"REVOLUT|FRAIS D'?ABONNEMENT|FRAIS BANCAIRES?|COMMISSION BANCAIRE", "627", 0.95),
    # --- Abonnements logiciels / SAAS / cloud (infrastructure numérique) ---
    (r"OPENAI|GOOGLE CLOUD|RUNWAY|REPLICATE|\bSAAS\b|ABONNEMENT LOGICIEL|CLOUD", "651", 0.95),
    # --- Recettes déterministes : cagnotte / prestation / virement reçu client ---
    (r"CAGNOTTE|PRESTATION|VIREMENT RECU|VIREMENT REÇU|CLIENT RECU|CLIENT REÇU", "706", 0.95),
    # --- Apports de l'exploitant / capital (entreprise individuelle) ---
    (r"FONDS AJOUT[ÉE]S|APPORT EN CAPITAL|APPORT EXPLOITANT", "108", 0.95),
    # --- Achats de matériel informatique grand public : 607 UNIQUEMENT au débit
    #     (un remboursement/crédit de ces enseignes n'est pas un achat). ---
    (r"\bFNAC\b|\bDARTY\b|\bBOULANGER\b|ACHAT MAT[ÉE]RIEL INFORMATIQUE", "_MATERIEL", 0.95),
    # --- Honoraires & frais juridiques (après EXPERTISE COMPTABLE existant) ---
    (r"INPI|GREFFE|TRIBUNAL|SELAS|AVOCAT|HONORAIRES|EXPERTISE COMPTABLE", "622", 0.95),
    # --- Énergie (élargissement de la règle EDF/ENGIE existante) ---
    (r"\bEDF\b|ENGIE|[ÉE]NERGIE|[ÉE]LECTRICIT[EÉ]", "6061", 0.95),
    # --- Télécom opérateurs (avant LA POSTE/COLISSIMO -> 626) ---
    (r"\bFREE\b|ORANGE|SFR\b|BOUYGUES|T[LÉ][É]COM", "626", 0.95),
    # --- Déplacements (avant MOBILE/FLUXMOBILE de la règle 626) ---
    (r"SNCF|TGV\b|BILLET TRAIN|D[EÉ]PLACEMENT", "625", 0.95),
    # --- Assurances (ajout MAIF à la règle MACIF/MAAF/ALLIANZ/AXA) ---
    (r"MACIF|MAIF|MAAF|GMF|ALLIANZ|AXA|ASSURANCE|MUTUELLE", "616", 0.95),
    # --- Impôts & taxes locales ---
    (r"IMPOTS|IMPÔTS|\bSIE\b|TAXE FONCI[EÈ]RE|\bCFE\b", "635", 0.95),
    # --- URSSAF (inchangé, toujours en tête des charges sociales) ---
    (r"URSSAF|COTISATION.{0,20}SOCIALE|SÉCURITÉ SOCIALE|SECURITE SOCIALE|CPAM|RETRETE|AGIRC|ARRCO", "431", 0.95),
    (r"EXPERTISE COMPTABLE|COMPTABLE MAITRE|CABINET.{0,20}(COMPTABLE|DURAND)|COMMISSAIRE AUX COMPTES", "622", 0.95),
    (r"LOYER|\bBAIL\b|LOCATION BUREAU", "613", 0.95),
    (r"SNCF|TGV\b|OUIGO|\bTER\b|TRANSILIEN|RATP|\bNAVIGO\b|BLABLACAR|BOLT\b|TAXI", "625", 0.93),
    (r"\bEDF\b|ENGIE|ELECTRICITE|ELECTRICITÉ|\bGAZ\b\b|EAU\b.*ABONNEMENT|FOURNITURE.{0,15}ENERGIE", "6061", 0.95),
    (r"\bFREE\b|MOBILE|ORANGE|SFR\b|BOUYGUES|TEL(?:É)?FIXE|ADSL|FIBRE|INTERNET|Frais postaux|LA POSTE|COLISSIMO|\bSOSH\b|\bRED\b", "626", 0.93),
    (r"AMAZON|ALIEXPRESS|LDLC|BOULANGER|FNAC|Cdiscount|DALENOU|FOURNISSEUR|ACHAT MARCHANDISES", "607", 0.93),
    # Ventes / encaissements clients. Le compte retenu dépend du SENS du flux :
    #   - flux entrant (montant > 0)  -> PRODUIT : 707 si vente de marchandises,
    #                                    sinon 706 (prestations, convention
    #                                    AICOUNTING), et "RECU" force 707 ;
    #   - flux sortant (montant < 0)  -> le libellé est ambigu (ex. "CLIENT"
    #                                    sur une facture fournisseur) -> 607.
    (r"MARCHANDISES?\b", "_PRODUIT", 0.92),
    (r"CLIENT|FACTURE|\bVENTE\b|ENCAISSEMENT|RÈGLEMENT.{0,15}CLIENT|REGLEMENT.{0,15}CLIENT", "_PRODUIT", 0.90),
    (r"AGIOS|INTÉRÊTS DÉBITEURS|INTERETS DEBITEURS", "661", 0.93),
    (r"COMMISSION BANQUE|TENUE DE COMPTE|FRAIS BANCAIRE", "627", 0.93),
    (r"SALAIRES|MASSE PAIE|PAIE\b|RÉMUNÉRATION DU PERSONNEL|REMUNERATION DU PERSONNEL", "421", 0.93),
]

_KEYWORD_COMPILED: list[tuple[re.Pattern, str, float]] = [
    (re.compile(pattern, re.IGNORECASE), compte, conf)
    for pattern, compte, conf in KEYWORD_RULES
]


def _hash_label(label: str) -> str:
    """Empreinte anonymisée (8 premiers caractères SHA-256) d'un libellé bancaire.

    RGPD / secret des affaires : les journaux ne doivent jamais contenir les
    libellés bancaires en clair (noms de clients, fournisseurs, montants).
    L'empreinte permet néanmoins de corréler les lignes de log entre elles.
    """
    return hashlib.sha256(str(label or "").encode()).hexdigest()[:8]


def _signed_amount(transaction: dict) -> Optional[float]:
    """
    Retourne le montant signé (>0 encaissement, <0 décaissement) d'une
    transaction normalisée, ou None si indéterminé.

    Priorité : "montant" explicite, sinon credit - debit.
    """
    m = transaction.get("montant")
    if m not in (None, ""):
        try:
            return float(m)
        except (TypeError, ValueError):
            pass
    credit, debit = transaction.get("credit"), transaction.get("debit")
    if credit or debit:
        try:
            return float(credit or 0.0) - float(debit or 0.0)
        except (TypeError, ValueError):
            return None
    return None


def _cache_key(label: str, montant: Optional[float]) -> tuple[str, str]:
    """Clé de cache : libellé normalisé + SENS du flux (S3.4).

    Le compte dépend du sens (« VIR CLIENT FACTURE » encaissé -> 707,
    décaissé -> 607 ; remboursement vs achat) : un même libellé ne doit pas
    réutiliser le résultat obtenu pour le sens opposé.
    """
    try:
        m = float(montant) if montant not in (None, "") else 0.0
    except (TypeError, ValueError):
        m = 0.0
    sens = "+" if m > 0 else "-" if m < 0 else "0"
    return " ".join(str(label or "").upper().split()), sens


def classify_by_rules(libelle: str, montant: Optional[float] = None) -> dict:
    """
    Classification déterministe par mots-clés PCG (aucun LLM requis).

    Paramètres :
        libelle : libellé bancaire (insensible à la casse / espaces).
        montant : montant signé si connu (>0 encaissement, <0 décaissement).
                  Il départage les comptes de classe 7 (produits) :
                    - flux sortant (montant < 0) avec CLIENT/FACTURE -> 607
                      (achat fournisseur),
                    - flux entrant (montant > 0) -> 707 (vente).

    Retourne un dict au format LLM :
        {compte_pcg, libelle_compte, confidence, explication, modele_utilise}
    Si aucun mot-clé ne correspond -> compte vide, confiance 0.0 (needs_review).
    """
    text = str(libelle or "").strip().upper()
    if not text:
        return {
            "compte_pcg": "", "libelle_compte": "", "confidence": 0.0,
            "explication": "Libellé vide.", "modele_utilise": "regles",
        }

    def _build(compte: str, matched: str) -> dict:
        return {
            "compte_pcg": compte,
            "libelle_compte": COMPTE_LIBELLES.get(compte, f"Compte PCG {compte}"),
            "confidence": conf,
            "explication": f"Règle par mot-clé '{matched}' -> compte {compte}.",
            "modele_utilise": "regles",
        }

    for pattern, compte, conf in _KEYWORD_COMPILED:
        m = pattern.search(text)
        if m:
            if compte == "_MATERIEL":
                # FNAC / DARTY / BOULANGER / matériel informatique :
                # 607 UNIQUEMENT si flux sortant (débit). Un crédit de ces
                # enseignes est un remboursement -> pas un achat : repli sur
                # la résolution produit/_PRODUIT puis poursuite des règles.
                if montant is not None and float(montant) < 0:
                    compte = "607"
                elif montant is None:
                    compte = "607"  # sens inconnu : hypothèse débit (achat)
                else:
                    continue  # crédit -> règle suivante (ex. remboursements)
            if compte == "_PRODUIT":
                # Résolution du pseudo-compte "_PRODUIT" : le compte retenu
                # dépend du SENS du flux et des indices du libellé.
                #   - "RECU" explicite prime sur le signe (recette client
                #     encaissée -> prestation de services 706) ;
                #   - un décaissement (montant < 0) n'est JAMAIS un produit
                #     -> requalification en achat 607 ;
                #   - sinon, produit : 707 si marchandises, 706 si prestation.
                if re.search(r"\bRECU\b", text):
                    compte = "706"  # recette client encaissée = prestation de services
                elif montant is not None and float(montant) < 0:
                    compte = "607"  # décaissement (fournisseur) => jamais un produit
                elif re.search(r"MARCHANDISES?\b", text):
                    compte = "707"  # vente de marchandises
                elif re.search(r"PRESTATION|HONORAIRE|ABONNEMENT", text):
                    compte = "706"  # prestation de services
                else:
                    compte = "707"  # par défaut : vente client (VIREMENT CLIENT FACTURE)
            return _build(compte, m.group(0))
    return {
        "compte_pcg": "", "libelle_compte": "", "confidence": 0.0,
        "explication": "Aucun mot-clé PCG reconnu ; classement manuel nécessaire.",
        "modele_utilise": "regles",
    }


class TransactionClassifier:
    """
    Service de classification PCG.

    Usage :
        clf = TransactionClassifier()
        r = clf.classify("CB AMAZON MARKETPLACE", 100.0)
        # -> {"compte_pcg": "607", "confidence": 0.93, "statut": "auto_validated", ...}
        results = clf.classify_transactions([
            {"id": 1, "date": "2026-03-12", "libelle": "CB AMAZON MARKETPLACE",
             "debit": 59.99, "credit": 0.0, "montant": -59.99},
        ])
        # -> [{..., "compte_pcg": "607", "confidence": 0.92,
        #      "statut": "auto_validated", ...}]
    """

    def __init__(
        self,
        llm: Optional[LLMClient] = None,
        confidence_threshold: Optional[float] = None,
        auto_use_rules: bool = True,
    ) -> None:
        self.llm: LLMClient = llm or LLMClient()
        self.auto_use_rules: bool = bool(auto_use_rules)
        self.confidence_threshold: float = float(
            confidence_threshold
            if confidence_threshold is not None
            else os.getenv("CONFIDENCE_THRESHOLD", os.getenv("PROMPT_CONFIDENCE_THRESHOLD", "0.90"))
        )
        # Cache (libellé, sens du flux) -> résultat : les relevés contiennent
        # beaucoup de doublons, mais le compte dépend du sens (S3.4).
        self._cache: dict[tuple[str, str], dict] = {}
        logger.info("TransactionClassifier prêt | seuil confiance = %.2f", self.confidence_threshold)

    # ------------------------------------------------------------------
    # API publique : classifier un libellé (dict retour + needs_review)
    # ------------------------------------------------------------------
    def classify(self, libelle: str, montant: float = 0.0) -> dict:
        """
        Classifie un libellé bancaire vers un compte PCG.

        Stratégie :
            1. Si ``auto_use_rules`` est activé (défaut), les règles par
               mots-clés sont appliquées en PRIORITÉ (déterminisme, rapidité).
            2. Sinon (ou si aucune règle ne matche), appel du LLM (Ollama).
            3. Si le LLM échoue / retourne un compte vide, repli sur les
               règles par mots-clés.

        Retourne un dict :
            {compte_pcg, libelle_compte, confidence, explication,
             modele_utilise, statut, needs_review}
            - statut ∈ {"auto_validated", "needs_review"}
            - needs_review = True si confidence < seuil (0.90 par défaut)
        """
        cache_key = _cache_key(libelle, montant)
        clean_key = cache_key[0]
        cached = self._cache.get(cache_key)
        result: Optional[dict] = dict(cached) if cached is not None else None

        if result is None:
            # 1) Règles déterministes en priorité si activées
            if self.auto_use_rules:
                rule_res = classify_by_rules(clean_key, montant)
                if rule_res["compte_pcg"]:
                    result = rule_res
            # 2) Appel LLM
            if result is None:
                t0 = time.perf_counter()
                try:
                    llm_res = self.llm.classify_transaction(
                        libelle=str(libelle or ""),
                        date="",
                        montant=float(montant or 0.0),
                        min_confidence=self.confidence_threshold,
                    )
                except Exception as exc:
                    logger.exception("Erreur inattendue du LLM pour hash=%s",
                                     _hash_label(clean_key))
                    llm_res = {"compte_pcg": "", "confidence": 0.0,
                               "explication": f"Erreur technique : {exc}",
                               "modele_utilise": "aucun"}
                logger.debug("Classification LLM (hash=%s) en %.2fs", _hash_label(clean_key),
                             time.perf_counter() - t0)
                result = dict(llm_res)
                # 3) Repli règles si le LLM n'a rien trouvé
                if not str(result.get("compte_pcg", "")).strip():
                    rule_res = classify_by_rules(clean_key, montant)
                    if rule_res["compte_pcg"]:
                        result = rule_res
            self._cache[cache_key] = dict(result)

        compte = str(result.get("compte_pcg", "")).strip()
        confidence = float(result.get("confidence", 0.0))
        needs_review = (not compte) or confidence < self.confidence_threshold

        enriched = {
            "compte_pcg": compte,
            "libelle_compte": result.get("libelle_compte")
                              or COMPTE_LIBELLES.get(compte, ""),
            "confidence": round(confidence, 3),
            "explication": result.get("explication", ""),
            "modele_utilise": result.get("modele_utilise", ""),
            "statut": "needs_review" if needs_review else "auto_validated",
            "needs_review": needs_review,
        }
        logger.info(
            "classify(hash=%s) -> %s (conf=%.2f) [%s]",
            _hash_label(clean_key), compte or "???", confidence, enriched["statut"],
        )
        return enriched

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
        cache_key = _cache_key(libelle, _signed_amount(transaction))
        clean_key = cache_key[0]  # normalisation espaces/casse

        cached = self._cache.get(cache_key)
        if cached is not None:
            logger.debug("Cache hit pour hash=%s", _hash_label(clean_key))
            result = dict(cached)
        else:
            t0 = time.perf_counter()
            # 1) Règles déterministes en priorité si activées (auto_use_rules)
            result = None
            if self.auto_use_rules:
                rule_res = classify_by_rules(clean_key, _signed_amount(transaction))
                if rule_res["compte_pcg"]:
                    result = rule_res
            # 2) Appel LLM si aucune règle n'a matché
            if result is None:
                try:
                    result = self.llm.classify_transaction(
                        libelle=libelle,
                        date=str(transaction.get("date", "")),
                        montant=float(transaction.get("montant", 0.0) or 0.0),
                        min_confidence=self.confidence_threshold,
                    )
                except Exception as exc:  # double sécurité : le client ne lève normalement jamais
                    logger.exception("Erreur inattendue du LLM pour hash=%s", _hash_label(clean_key))
                    result = {
                        "compte_pcg": "",
                        "libelle_compte": "",
                        "confidence": 0.0,
                        "explication": f"Erreur technique : {exc}",
                        "modele_utilise": "aucun",
                    }
                # 3) Repli règles si le LLM retourne un compte vide
                if not str(result.get("compte_pcg", "")).strip():
                    rule_res = classify_by_rules(clean_key, _signed_amount(transaction))
                    if rule_res["compte_pcg"]:
                        result = rule_res
            logger.debug("Classification (hash=%s) en %.2fs", _hash_label(clean_key),
                         time.perf_counter() - t0)
            self._cache[cache_key] = dict(result)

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
            "Transaction #%s (hash=%s) -> %s (conf=%.2f) [%s]",
            transaction.get("id", "?"), _hash_label(clean_key), compte or "???", confidence, statut,
        )
        return enriched

    # ------------------------------------------------------------------
    # Lot de transactions
    # ------------------------------------------------------------------
    def classify_transactions(
        self,
        transactions: Iterable[dict],
        progress_cb: Optional[Callable[[int, int], None]] = None,
    ) -> list[dict]:
        """
        Classifie une liste de transactions normalisées.
        Retourne la liste complète avec statut de validation pour chacune.
        Ne lève pas d'exception par transaction : un échec LLM devient un
        "needs_review" avec confidence 0.0.

        Paramètres :
            progress_cb : callback optionnel ``progress_cb(done, total)`` appelé
                après CHAQUE transaction traitée (règles déterministes OU LLM),
                y compris en cas de succès depuis le cache. Permet à l'appelant
                (endpoint /api/v1/classify) d'exposer une progression réelle en
                pourcentage pendant les classifications longues. Les exceptions
                levées par le callback sont ignorées (elles ne doivent jamais
                interrompre la classification).
        """
        tx_list = list(transactions)
        if not tx_list:
            logger.warning("classify_transactions appelé avec une liste vide")
            return []

        logger.info("Début classification de %d transaction(s)…", len(tx_list))
        t0 = time.perf_counter()
        results: list[dict] = []
        total = len(tx_list)
        for done, tx in enumerate(tx_list, start=1):
            results.append(self.classify_one(tx))
            if progress_cb is not None:
                try:
                    progress_cb(done, total)
                except Exception:
                    logger.debug("progress_cb erreur (ignorée) à %d/%d", done, total)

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
