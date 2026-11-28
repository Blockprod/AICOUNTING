"""
AICOUNTING - Phase 3
Moteur LLM de rédaction juridique contextualisée (PV d'AG, déclaration de confidentialité).

Principes :
- Les DONNÉES CHIFFRÉES sont injectées dans le prompt (jamais inventées par le LLM).
- Le LLM rédige uniquement la PROSE JURIDIQUE (ton formel français).
- Modèle COMPLEX prioritaire : qwen2.5:32b.
- Fallback : devstral-small-2 puis devstral si indisponibles.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Optional

try:  # Import défensif : le module doit rester importable sans LLMClient.
    from app.services.llm_client import LLMClient  # type: ignore
except ImportError:  # pragma: no cover
    try:
        from .llm_client import LLMClient  # type: ignore
    except ImportError:
        LLMClient = None  # type: ignore


# Chaîne de modèles : COMPLEX d'abord, fallbacks ensuite.
MODEL_CHAIN = ["qwen2.5:32b", "qwen2.5:32b-instruct", "devstral-small-2", "devstral"]


class LLMDocumentWriter:
    """Rédaction LLM des documents juridiques INPI avec données chiffrées injectées."""

    def __init__(self, client: Optional[Any] = None):
        self.client = client or self._build_client()

    # ------------------------------------------------------------------ #
    @staticmethod
    def _build_client() -> Optional[Any]:
        if LLMClient is None:
            return None
        try:
            return LLMClient()
        except Exception:
            return None

    def _query(self, system_prompt: str, user_prompt: str) -> Optional[str]:
        """Interroge Ollama via LLMClient en essayant la chaîne de modèles."""
        if self.client is None:
            return None
        models = list(MODEL_CHAIN)
        # Si LLMClient expose une notion de modèle COMPLEX, l'utiliser en priorité.
        for model in models:
            try:
                result = self.client.query(prompt=user_prompt, model=model)
                if isinstance(result, dict):
                    text = result.get("response") or result.get("content") or ""
                else:
                    text = str(result or "")
                text = text.strip()
                if len(text) >= 80:
                    return text
            except Exception:
                continue
        return None

    # ------------------------------------------------------------------ #
    # PV D'ASSEMBLÉE GÉNÉRALE                                             #
    # ------------------------------------------------------------------ #
    def draft_pv_ag_contextualized(self, data: dict) -> str:
        """Rédige la prose du PV d'AGO avec les données chiffrées injectées.

        Retourne un fragment HTML/texte prêt à être inséré dans le template
        ``pv_ag.html``. En cas d'indisponibilité du LLM, retourne une chaîne
        vide : le template Jinja2 (déterministe) sert alors de repli complet.
        """
        company = data.get("company", {})
        fiscal_year = data.get("fiscal_year", {})
        system = (
            "Tu es un expert juriste spécialisé en droit des sociétés françaises. "
            "Rédigez exclusivement de la prose juridique au ton formel, en français. "
            "N'inventez AUCUN chiffre : utilisez uniquement les montants fournis. "
            "Répondez en HTML simple (<p>, <strong>, <ol>, <li>), sans <html>/<body>."
        )
        user = f"""Rédigez les considerant et résolutions du PROCÈS-VERBAL d'Assemblée Générale Ordinaire
d'approbation des comptes annuels et d'affectation du résultat, pour la société :

Dénomination : {company.get('name', '[NOM_SOCIETE]')}
Forme juridique : {company.get('legal_form', 'SARL')}
SIREN : {company.get('siren', '[SIREN]')}
Exercice clos : {fiscal_year.get('start', '?')} au {fiscal_year.get('end', '[EXERCICE]')}
Résultat net de l'exercice : {data.get('resultat_net', '[RESULTAT_NET]')} EUR
Capitaux propres : {data.get('capitaux_propres', '[CAPITAUX_PROPRES]')} EUR
Affectation décidée : {data.get('affectation', 'report à nouveau')}

Structure attendue :
1. Exposé (quatorze considerant(s)) rappelant la convocation, la présentation des comptes
   (bilan, compte de résultat, annexe) par le(s) gérant(s), et l'arrêté des comptes à la date de clôture.
2. Première résolution : approbation des comptes annuels de l'exercice clos tels qu'ils ont été présentés,
   faisant apparaître le résultat net de {data.get('resultat_net', '[RESULTAT_NET]')} euros.
3. Deuxième résolution : affectation du résultat ({data.get('affectation', 'report à nouveau')}).
4. Troisième résolution : pouvoirs pour accomplir toutes formalités.
Terminez par « L'assemblée générale ordinaire est levée. »"""
        return self._query(system, user) or ""

    # ------------------------------------------------------------------ #
    # DÉCLARATION DE CONFIDENTIALITÉ                                      #
    # ------------------------------------------------------------------ #
    def draft_confidentiality_contextualized(self, data: dict) -> str:
        """Rédige la motivation juridique de la déclaration de confidentialité.

        Références légales imposées : articles L.123-22 et L.232-26 du Code de commerce,
        secret des affaires (directive UE 2016/943, art. L.151-1 du Code de commerce).
        """
        company = data.get("company", {})
        fiscal_year = data.get("fiscal_year", {})
        system = (
            "Tu es un expert juriste français en droit comptable et secret des affaires. "
            "Ton strict, administratif, en français. N'invente aucun chiffre. "
            "Réponds en HTML simple (<p>, <em>, <strong>)."
        )
        user = f"""Rédigez la motivation d'une DÉCLARATION DE CONFIDENTIALITÉ DES COMPTES ANNUELS
(demande de non-publication au greffe du tribunal de commerce) pour :

Société : {company.get('name', '[NOM_SOCIETE]')} ({company.get('legal_form', 'SARL')})
SIREN : {company.get('siren', '[SIREN]')}
Exercice concerné : clos le {fiscal_year.get('end', '[EXERCICE]')}
Chiffre d'affaires : {data.get('chiffre_affaires', 'non communiqué')} EUR
Total bilan : {data.get('total_bilan', 'non communiqué')} EUR

Points obligatoires à développer :
- Fondement : articles L.123-22 et L.232-26 du Code de commerce (modalités de publicité
  des comptes annuels et confidentialité accordée aux petites entreprises).
- Motif : la divulgation porterait atteinte à la sécurité commerciale et aux intérêts
  économiques de la société ; les comptes contiennent des informations couvertes par le
  secret des affaires (directive (UE) 2016/943, article L.151-1 du Code de commerce).
- Mention que la déclaration est établie pour servir et valoir ce que de droit.
Longueur : 3 paragraphes maximum."""
        return self._query(system, user) or ""

    # ------------------------------------------------------------------ #
    @staticmethod
    def strip_markdown(text: str) -> str:
        """Nettoie d'éventuels artefacts Markdown produits par le LLM."""
        text = re.sub(r"^```(?:html)?\s*|\s*```$", "", text.strip(), flags=re.MULTILINE)
        return text.strip()
