"""
AICOUNTING - Rédaction de documents légaux via LLM (qwen2.5:32b)
================================================================
Utilise le modèle COMPLEX (qwen2.5:32b par défaut) pour rédiger :
    - le Procès-Verbal d'Assemblée Générale Ordinaire annuelle (4 résolutions)
    - la Mention / Déclaration de confidentialité

⚠️ Principe de sécurité : les DONNÉES CHIFFRÉES ne sont jamais inventées par
   le LLM — elles sont injectées dans le prompt depuis l'AccountingEngine et
   les états financiers, et le prompt impose de les reprendre à l'identique.
   En cas d'indisponibilité du LLM, des textes juridiques standards de
   fallback (déterministes) sont retournés : la chaîne ne casse jamais.

Variables d'environnement :
    OLLAMA_MODEL_DOCUMENTS  (défaut : qwen2.5:32b-instruct-q4_K_M)
"""

from __future__ import annotations

import logging
import os
from typing import Optional

from app.llm_client import LLMClient

logger = logging.getLogger("aiccounting.docwriter")

# ---------------------------------------------------------------------------
# Prompts de rédaction
# ---------------------------------------------------------------------------
PV_AG_SYSTEM = """Tu es un juriste spécialisé en droit des sociétés françaises \
(SAS/SARL), rédacteur officiel de procès-verbaux d'assemblées générales.
Tu rédiges dans un style juridique sobre, formel, en français, au format HTML \
(uniquement des balises <p>, <strong>, <em>, <ul>, <li>). Aucune balise <html>/<body>, aucun markdown.
INTERDICTION absolue de modifier ou d'inventer un montant, une date ou un numéro \
comptable : tu reprends EXACTEMENT les données fournies."""

PV_AG_PROMPT_TEMPLATE = """Rédige la {resolution} du PV d'AG ordinaire annuelle d'approbation \
des comptes de la société {company_name} ({legal_form}, capital {capital} €, siège : {address}, \
RCS {rcs}), pour l'exercice clos le {cloture}.

DONNÉES COMPTABLES À UTILISER TELLES QUELLES (ne rien modifier) :
- Total bilan (actif = passif) : {total_actif} €
- Chiffre d'affaires : {ca} €
- Résultat net de l'exercice : {resultat} € ({nature_resultat})
- Report à nouveau antérieur : {rna} €

CONSIGNES POUR LA {resolution} :
{consignes}

Longueur : 120 à 220 mots. Format HTML uniquement."""

CONFIDENTIALITE_SYSTEM = """Tu es un avocat en droit des affaires français spécialisé \
en protection du secret des affaires (loi n°2018-670, art. L.151-1 s. du code de commerce) \
et en conformité RGPD. Tu rédiges des mentions et déclarations de confidentialité \
juridiquement solides, en français, au format HTML (<p>, <strong>, <ul>, <li> uniquement)."""

CONFIDENTIALITE_PROMPT_TEMPLATE = """Rédige une déclaration de confidentialité pour le dossier \
comptable annuel de la société {company_name} ({legal_form} — RCS {rcs}), exercice clos le {cloture}.

Le document doit couvrir, dans cet ordre :
1. Objet et périmètre (états financiers, FEC, grand livre, documents fiscaux) ;
2. Personnes habilitées à communication (associés, dirigeants, expert-comptable, CAC, banque, administrations) ;
3. Interdiction de reproduction/divulgation sans accord écrit ;
4. Fondements légaux : secret des affaires (L.151-1 s. c. com.), RGPD (UE 2016/679), secret professionnel de l'expert-comptable (ord. 1945) ;
5. Sanctions encourues (civiles et pénales, L.151-6 c. com.) ;
6. Durée : 5 ans à compter de la clôture de l'exercice.

Longueur : 250 à 400 mots. Format HTML uniquement."""


class LLMDocumentWriter:
    """
    Rédige PV d'AG et déclaration de confidentialité via le LLM complexe
    (qwen2.5:32b recommandé), avec fallback sur des textes standards si
    le modèle est indisponible.
    """

    def __init__(self, llm: Optional[LLMClient] = None) -> None:
        self.llm = llm or LLMClient()
        # Le modèle "complex" est le modèle documentaire demandé (qwen2.5:32b)
        self.model: str = os.getenv(
            "OLLAMA_MODEL_DOCUMENTS",
            self.llm.complex_model if "qwen" in self.llm.complex_model.lower()
            else "qwen2.5:32b-instruct-q4_K_M",
        )
        logger.info("LLMDocumentWriter prêt | modèle=%s", self.model)

    # ------------------------------------------------------------------
    # Appel brut d'un modèle (réutilise la robustesse de LLMClient._ask_model
    # mais sans contrainte format=json : ici on veut du texte HTML)
    # ------------------------------------------------------------------
    def _generate_text(self, system: str, user: str) -> Optional[str]:
        try:
            import ollama as ollama_sdk
            # Client explicite (S3.3) : même hôte et même TIMEOUT que la
            # classification (LLMClient). L'appel module ollama.chat() n'avait
            # pas de timeout : un modèle bloqué figeait la génération du PV.
            client = ollama_sdk.Client(host=self.llm.host, timeout=self.llm.timeout)
            resp = client.chat(
                model=self.model,
                messages=[{"role": "system", "content": system},
                          {"role": "user", "content": user}],
                options={"temperature": 0.4, "num_ctx": 8192},
            )
            text = (resp["message"]["content"] or "").strip()
            if text:
                return text
        except Exception as exc:
            logger.warning("LLMDocumentWriter : modèle %s indisponible (%s)", self.model, exc)
        # Fallback REST
        try:
            r = self.llm._http.post(
                "/api/chat",
                json={
                    "model": self.model,
                    "messages": [{"role": "system", "content": system},
                                 {"role": "user", "content": user}],
                    "stream": False,
                    "options": {"temperature": 0.4, "num_ctx": 8192},
                },
            )
            r.raise_for_status()
            return (r.json().get("message", {}).get("content") or "").strip() or None
        except Exception as exc:
            logger.error("LLMDocumentWriter : fallback REST échoué : %s", exc)
            return None

    # ------------------------------------------------------------------
    # Données agrégées injectées dans les prompts
    # ------------------------------------------------------------------
    @staticmethod
    def _context(company: dict, fiscal_year: dict, bilan: dict, cr: dict) -> dict:
        resultat = str(cr.get("resultat", "0.00"))
        return {
            "company_name": company.get("name", "la société"),
            "legal_form": company.get("legal_form", "SAS"),
            "capital": company.get("capital", "—"),
            "address": company.get("address", "—"),
            "rcs": f"{company.get('city', '')} {company.get('rcs', '')}".strip() or "—",
            "cloture": fiscal_year.get("end_date", "—"),
            "total_actif": bilan.get("total_actif", "—"),
            "ca": cr.get("sig_detaillee", {}).get("ventes_ht", "—"),
            "resultat": resultat,
            "nature_resultat": "bénéfice" if not resultat.startswith("-") else "perte",
            "rna": company.get("report_a_nouveau", "0.00"),
        }

    # ------------------------------------------------------------------
    # PV d'AG — 4 résolutions
    # ------------------------------------------------------------------
    RESOLUTIONS = [
        ("première résolution (approbation des comptes)",
         "Approbation des comptes annuels (bilan, compte de résultat, annexe) tels que présentés "
         "par la présidence, constatation du résultat, quitus de la gestion."),
        ("deuxième résolution (affectation du résultat)",
         "Affectation du résultat : mentionner dotations/report à nouveau éventuel, et préciser "
         "qu'aucun dividende n'est distribué si perte. Rappel de la règle des 3 derniers exercices."),
        ("troisième résolution (conventions réglementées)",
         "Prise d'acte qu'aucune convention réglementée (art. L.225-38 c. com.) n'a été conclue "
         "au cours de l'exercice, approbation le cas échéant."),
        ("quatrième résolution (pouvoirs)",
         "Pouvoirs au porteur d'une copie/expédient du PV pour effectuer le dépôt des comptes "
         "annuels au greffe (via INPI) dans les 6 mois de la clôture."),
    ]

    def write_pv_ag(self, company: dict, fiscal_year: dict, bilan: dict, cr: dict) -> dict:
        """
        Retourne {"resolutions": {1..4: html}, "modele": str, "fallback": bool}.
        Chaque résolution tombe sur un texte juridique standard si le LLM échoue.
        """
        ctx = self._context(company, fiscal_year, bilan, cr)
        out: dict = {"modele": self.model, "fallback": False, "resolutions": {}}

        for i, (name, consignes) in enumerate(self.RESOLUTIONS, start=1):
            prompt = PV_AG_PROMPT_TEMPLATE.format(resolution=name, consignes=consignes, **ctx)
            html = self._generate_text(PV_AG_SYSTEM, prompt)
            if not html:
                out["fallback"] = True
                html = FALLBACK_RESOLUTIONS[i].format(**ctx)
                logger.info("Résolution %d : texte de fallback utilisé", i)
            out["resolutions"][i] = self._clean_html(html)
        return out

    # ------------------------------------------------------------------
    # Confidentialité
    # ------------------------------------------------------------------
    def write_confidentiality(self, company: dict, fiscal_year: dict) -> str:
        ctx = self._context(company, fiscal_year, {}, {})
        prompt = CONFIDENTIALITE_PROMPT_TEMPLATE.format(**ctx)
        html = self._generate_text(CONFIDENTIALITE_SYSTEM, prompt)
        if not html:
            logger.info("Confidentialité : texte de fallback utilisé")
            html = FALLBACK_CONFIDENTIALITE.format(**ctx)
        return self._clean_html(html)

    # ------------------------------------------------------------------
    @staticmethod
    def _clean_html(text: str) -> str:
        """Nettoie la sortie LLM : retire les fences markdown éventuelles puis
        filtre le HTML par liste blanche (S3.2 : ni script, ni attribut)."""
        from app.services.html_sanitizer import sanitize_llm_html

        t = text.strip()
        for fence in ("```html", "```"):
            if t.startswith(fence):
                t = t[len(fence):]
            if t.endswith("```"):
                t = t[:-3]
        return sanitize_llm_html(t.strip())


# ---------------------------------------------------------------------------
# Textes juridiques standards (fallback déterministe, jamais bloquant)
# ---------------------------------------------------------------------------
FALLBACK_RESOLUTIONS = {
    0: "",
    1: ("<p>L'assemblée générale, après avoir pris connaissance de la présentation faite par la "
        "présidence, approuve tels qu'ils ont été présentés les comptes annuels de l'exercice clos "
        "le {cloture}, comprenant le bilan d'un total de {total_actif} € et le compte de résultat "
        "se soldant par un {nature_resultat} de {resultat} €, ainsi que l'annexe.</p>"
        "<p>Elle donne quitus entier et sans réserve de sa gestion au dirigeant.</p>"),
    2: ("<p>L'assemblée générale décide d'affecter le résultat de l'exercice, soit {resultat} €, "
        "conformément aux dispositions légales et statutaires. Le report à nouveau antérieur s'élève "
        "à {rna} €. Aucun distribution de dividendes n'est réalisée au titre du présent exercice.</p>"),
    3: ("<p>L'assemblée générale prend acte, conformément aux dispositions de l'article L.225-38 du "
        "code de commerce, qu'aucune convention soumise à autorisation n'a été conclue ou exécutée "
        "au cours de l'exercice clos le {cloture}.</p>"),
    4: ("<p>L'assemblée générale confère tous pouvoirs au porteur d'une copie ou d'un expédition du "
        "présent procès-verbal à l'effet d'accomplir toutes les formalités légales de dépôt des "
        "comptes annuels auprès du greffe du tribunal de commerce compétent, notamment par "
        "l'intermédiaire du guichet unique de l'INPI, dans le délai de six mois à compter de la "
        "clôture de l'exercice.</p>"),
}

FALLBACK_CONFIDENTIALITE = (
    "<p><strong>Objet.</strong> Le présent dossier comptable de la société {company_name} "
    "({legal_form} — RCS {rcs}) au titre de l'exercice clos le {cloture} — comprenant états "
    "financiers, grand livre, fichier des écritures comptables (FEC) et documents fiscaux — "
    "revêt un caractère strictement confidentiel.</p>"
    "<p><strong>Destinataires habilités.</strong> Sont seules habilitées à en prendre "
    "communication : les associés et dirigeants, l'expert-comptable et, le cas échéant, le "
    "commissaire aux comptes, les établissements bancaires et les administrations fiscales et "
    "sociales, dans la limite de leurs missions respectives.</p>"
    "<p><strong>Interdictions.</strong> Toute reproduction, représentation, diffusion, extraction "
    "ou communication à un tiers non autorisé, totale ou partielle, est interdite sans accord "
    "écrit préalable de la direction.</p>"
    "<p><strong>Fondements.</strong> Ces informations sont protégées au titre du secret des "
    "affaires (loi n°2018-670 du 30 juillet 2018 ; art. L.151-1 et suivants du code de "
    "commerce), du règlement (UE) 2016/679 (RGPD) pour les données personnelles, et du secret "
    "professionnel de l'expert-comptable (ordonnance du 19 septembre 1945).</p>"
    "<p><strong>Sanctions.</strong> Toute atteinte au secret des affaires expose son auteur à "
    "des dommages et intérêts ainsi qu'aux peines prévues à l'article L.151-6 du code de "
    "commerce (2 ans d'emprisonnement et 300 000 € d'amende, portés à 5 ans et 500 000 € au "
    "titre du recel).</p>"
    "<p><strong>Durée.</strong> L'obligation de confidentialité demeure pendant 5 ans à compter "
    "de la clôture de l'exercice concerné.</p>"
)
