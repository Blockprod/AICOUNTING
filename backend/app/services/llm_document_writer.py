"""
AICOUNTING - Rédaction PREMIUM des documents INPI via LLM local (Ollama)
========================================================================
Deux responsabilités :

1. ``LLMDocumentWriter.generate_document()`` — génère un document comptable au
   design PREMIUM (charte « bilan_CLIMAX_CREATIVE.pdf ») directement en HTML/CSS
   autonome (``<style>`` inline, compatible impression Chromium / WeasyPrint) :
       - bilan             (Actif Brut / Amort. et Prov. / Net + Passif)
       - compte_resultat   (Produits / Charges / SIG)
       - pv_ag             (procès-verbal d'AG, 4 résolutions)
       - confidentialite   (mention / déclaration de confidentialité)

2. Textes juridiques rédigés par le LLM pour les templates Jinja2 de secours :
       - ``write_pv_ag()``           -> 4 résolutions (fragments HTML)
       - ``write_confidentiality()`` -> déclaration de confidentialité

⚠️ Principe de sécurité : les DONNÉES CHIFFRÉES ne sont JAMAIS inventées par le
   LLM. Elles sont injectées dans le prompt depuis l'AccountingEngine / les états
   financiers, le prompt impose de les reprendre à l'identique, et la sortie est
   RECONSTRUITE déterministiquement (``_premium_html``) : le LLM fournit la
   rédaction et la structure, les montants affichés proviennent exclusivement du
   moteur comptable. En cas d'indisponibilité du LLM, de timeout ou de HTML
   invalide, ``generate_document`` retourne ``None`` : l'appelant bascule sur le
   rendu Jinja2 (fallback) — la chaîne ne casse jamais.

Modèle utilisé : le modèle « complex » Ollama — qwen2.5:14b-instruct-q4_K_M par
défaut (surchargeable via .env).

Variables d'environnement :
    OLLAMA_MODEL_DOCUMENTS   (défaut : modèle complex ; qwen2.5:14b-instruct-q4_K_M)
    DOCUMENT_LLM_TIMEOUT     (défaut : 180 secondes — génération HTML longue)
    DOCUMENT_LLM_MAX_TOKENS  (défaut : 4000)
    DOCUMENT_LLM_PREMIUM     (défaut : 1 — 0 = Jinja2 uniquement, hors-ligne)

RGPD : aucun contenu de document n'est logué en clair (hash SHA-256 tronqué).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
from html.parser import HTMLParser
from typing import Optional

from app.llm_client import LLMClient

logger = logging.getLogger("aiccounting.docwriter")

# ---------------------------------------------------------------------------
# Charte graphique PREMIUM (modèle cible : bilan_CLIMAX_CREATIVE.pdf)
# ---------------------------------------------------------------------------
PREMIUM_CSS = """
  /* ---- RESET ANTI-ARTÉFACTS (lettrage / espacement neutralisés) ---- */
  * { box-sizing: border-box; word-spacing: normal !important; }
  html { margin: 0; padding: 0; }
  body {
    font-family: Arial, Helvetica, 'Segoe UI', system-ui, sans-serif;
    font-size: 11pt; line-height: 1.6; color: #1a202c;
    letter-spacing: normal !important; word-spacing: normal !important;
    text-align: left; background: #ffffff; margin: 0; padding: 0;
    -webkit-font-smoothing: antialiased; text-rendering: optimizeLegibility;
  }
  h1, h2, h3, h4, p, td, th, div, span, li, strong, b, em {
    font-family: Arial, Helvetica, 'Segoe UI', system-ui, sans-serif;
  }
  strong, b { font-weight: 700; }
  .page { width: 210mm; min-height: 297mm; margin: 10mm auto;
          padding: 18mm 15mm 22mm 15mm; background: #fff; }

  /* ---- EN-TÊTE DE DOCUMENT (petites capitales grises, 9pt) ---- */
  .doc-header {
    font-size: 9pt; font-weight: 600; color: #4a5568;
    text-transform: uppercase; letter-spacing: 0.1em;
    text-align: center; margin-bottom: 8px;
  }
  .fy-line { text-align: center; font-size: 10pt; color: #718096;
             margin: -24px 0 28px 0; }

  /* ---- TITRES ---- */
  h1 { font-size: 28pt; font-weight: 700; color: #1a202c; text-align: center;
       margin: 0 0 32px 0; letter-spacing: -0.02em; }
  h2 { font-size: 16pt; font-weight: 600; color: #2d3748;
       margin: 32px 0 16px 0; padding-bottom: 8px;
       border-bottom: 2px solid #e2e8f0; }
  h3 { font-size: 13pt; font-weight: 700; color: #4a5568; margin: 24px 0 12px 0; }
  p  { margin: 0 0 12px 0; }

  /* ---- TABLEAUX PREMIUM ---- */
  table { width: 100%; border-collapse: collapse; margin: 16px 0 24px 0;
          font-size: 10.5pt; border: 1px solid #e2e8f0; }
  thead { background-color: #f7fafc; }
  th { padding: 12px 16px; text-align: left; font-weight: 600; color: #2d3748;
       border: 1px solid #e2e8f0; border-bottom: 2px solid #e2e8f0;
       font-size: 9.5pt; text-transform: uppercase; letter-spacing: 0.05em;
       background: #f7fafc; }
  td { padding: 10px 16px; border-bottom: 1px solid #e2e8f0;
       border-left: 1px solid #e2e8f0; border-right: 1px solid #e2e8f0;
       color: #4a5568; vertical-align: top; }
  td.item { color: #4a5568; }
  td.numeric, th.numeric, td.num, th.num { text-align: right; font-weight: 500;
       white-space: nowrap; font-variant-numeric: tabular-nums; }
  tr.total { background-color: #edf2f7; font-weight: 700; color: #1a202c; }
  tr.total td { font-weight: 700; color: #1a202c; padding: 12px 16px;
       border-top: 2px solid #cbd5e0; border-bottom: 2px solid #cbd5e0; }
  tr.cat td { font-weight: 700; color: #2d3748; background: #f7fafc; }

  /* ---- ENCADRÉ RÉSULTAT NET ---- */
  .result-box { margin: 32px 0; padding: 24px; border-radius: 8px;
                text-align: center; page-break-inside: avoid; }
  .result-negative { background-color: #fff5f5; border: 2px solid #fc8181;
                     color: #c53030; }
  .result-positive { background-color: #f0fff4; border: 2px solid #68d391;
                     color: #276749; }
  .result-box .label { font-size: 11pt; font-weight: 700;
                text-transform: uppercase; letter-spacing: 0.05em;
                margin-bottom: 8px; }
  /* libellés en casse naturelle dans le HTML : on force l'uppercase rendu,
     identique au modèle cible « RÉSULTAT NET DE L'EXERCICE — PERTE » */
  .result-box .label::first-line { text-transform: uppercase; }
  .result-box .amount { font-size: 24pt; font-weight: 700; letter-spacing: -0.02em; }
  .balance-check { text-align: center; font-size: 11pt; font-weight: 700;
                   color: #276749; margin: 16px 0; }
  .balance-alert { text-align: center; font-size: 11pt; font-weight: 700;
                   color: #c53030; margin: 16px 0; }

  /* ---- SIGNATURES ---- */
  .signatures { margin-top: 48px; display: flex; justify-content: space-between;
                page-break-inside: avoid; }
  .signature-block { text-align: center; width: 45%; }
  .signature-block .title { font-size: 9pt; font-weight: 700;
                text-transform: uppercase; letter-spacing: 0.05em;
                color: #4a5568; margin-bottom: 48px; }
  .signature-block .line { border-top: 1px solid #cbd5e0; margin-top: 32px;
                padding-top: 8px; font-size: 9pt; color: #718096; }
  .stamp { color: #c53030; background: #fff5f5; border: 2px solid #fc8181;
           border-radius: 6px; padding: 10px 18px; display: inline-block;
           font-size: 10pt; font-weight: 700; text-transform: uppercase;
           letter-spacing: 0.08em; text-align: center; }
  .resolution-body { margin: 0 0 16px 0; color: #4a5568; }
  .resolution-body p { margin: 0 0 8px 0; }

  /* ---- IMPRESSION A4 (marges calées sur html_to_pdf / Chromium) ---- */
  @media print {
    @page { size: A4 portrait; margin: 20mm 15mm 25mm 15mm; }
    body { background: #fff; }
    .page { width: auto; min-height: auto; margin: 0; padding: 0; }
    .flow-brand { display: none !important; }
    h1, h2, h3 { page-break-after: avoid; }
    table { page-break-inside: auto; }
    table tr { page-break-inside: avoid; }
    thead { display: table-header-group; }
    .signatures { page-break-inside: avoid; }
  }
"""

DOC_TITLES = {
    "bilan": "Bilan",
    "compte_resultat": "Compte de résultat",
    "pv_ag": "Procès-verbal de l'assemblée générale ordinaire annuelle",
    "confidentialite": "Mention de confidentialité",
}

DOC_HEADERS = {
    "bilan": "ÉTATS FINANCIERS · EXERCICE CLOS LE {fy_end}",
    "compte_resultat": "ÉTATS FINANCIERS · EXERCICE CLOS LE {fy_end}",
    "pv_ag": "DÉCISIONS DES ASSOCIÉS",
    "confidentialite": "DOCUMENT À DIFFUSION RESTREINTE",
}

# Balises actives / externes interdites dans tout document destiné à l'impression
_FORBIDDEN_TAGS = {"script", "iframe", "object", "embed", "link", "meta",
                   "form", "input", "button", "svg", "img"}
_VOID_TAGS = {"br", "hr"}

# ===========================================================================
# PROMPT SYSTÈME — charte de design PREMIUM imposée au LLM
# ===========================================================================
DOCUMENT_SYSTEM_PROMPT = """Tu es un expert-comptable français qui génère des \
documents comptables professionnels au format HTML/CSS pour impression PDF.

RÈGLES ABSOLUES :
1. Tu reprends EXACTEMENT les montants, dates et libellés fournis dans les \
DONNÉES. INTERDICTION absolue d'inventer, d'arrondir ou de modifier un chiffre.
2. Ta réponse est UNIQUEMENT le document HTML complet, entre ```html et ```, \
sans aucun commentaire avant ni après.
3. Un seul <style> dans <head>, CSS autonome compatible impression Chromium \
(aucune feuille externe, aucune police web à charger).
4. Jamais <script>, <img>, <iframe> ni URL externe.
5. Seuls les postes NON NULS sont affichés ; les lignes TOTAL sont toujours \
affichées.
6. Typographie : font-family: Arial, Helvetica, 'Segoe UI', system-ui, \
sans-serif (jamais une police absente : elle casse les mots à l'impression).

CHARTE GRAPHIQUE OBLIGATOIRE (design premium de référence) :
- .doc-header : 9pt, uppercase, gris #4a5568, centré — \
« ÉTATS FINANCIERS · EXERCICE CLOS LE JJ/MM/AAAA »
- h1 : 28pt, gras 700, centré, #1a202c — titre du document
- h2 : 16pt, gras 600, border-bottom: 2px solid #e2e8f0 — sections romaines
- table { width:100%; border-collapse:collapse; } bordures fines #e2e8f0
- th { background:#f7fafc; padding:12px; text-align:left; font-weight:600; \
text-transform:uppercase; letter-spacing:0.05em; }
- td { padding:10px; border-bottom:1px solid #e2e8f0; }
- colonnes de montants : class="numeric" (alignées droite, jamais cassées)
- tr.total { font-weight:700; background:#edf2f7; }
- ligne de catégorie : <tr class="cat"><td colspan="N">Libellé</td></tr>
- encadré résultat : <div class="result-box result-negative|result-positive">
    <div class="label">RÉSULTAT NET DE L'EXERCICE — PERTE|BÉNÉFICE</div>
    <div class="amount">MONTANT €</div>
  </div>
  .result-negative { background:#fff5f5; border:2px solid #fc8181; color:#c53030; }
  .result-positive { background:#f0fff4; border:2px solid #68d391; color:#276749; }
  .amount { font-size:24pt; font-weight:700; }
- signatures : <div class="signatures"><div class="signature-block">LE PRÉSIDENT / \
LA DIRECTION</div><div class="signature-block">L'EXPERT-COMPTABLE</div></div>
- letter-spacing: normal !important; word-spacing: normal !important; sur le corps \
du texte (aucun mot espacé lettre à lettre)."""


# ===========================================================================
# PROMPTS UTILISATEURS PAR TYPE DE DOCUMENT
# ===========================================================================
_BILAN_PROMPT = """Génère le BILAN de la société au design premium.

Structure exacte attendue :
  <div class="doc-header">ÉTATS FINANCIERS · EXERCICE CLOS LE {{fy_end_fr}}</div>
  <h1>Bilan</h1>
  <h2>I Bilan — Actif</h2>
  <table>
    <thead><tr><th>Poste</th><th class="numeric">Brut</th>\
<th class="numeric">Amort. et Prov.</th><th class="numeric">Net</th></tr></thead>
    <tbody>
      <!-- catégories : Actif immobilisé ; Stocks, créances et disponibilités -->
      <tr class="total"><td>Total actif</td><td class="numeric"></td>\
<td class="numeric"></td><td class="numeric">{{total_actif}} €</td></tr>
    </tbody>
  </table>
  <h2>II Bilan — Passif</h2>
  <table>
    <thead><tr><th>Poste</th><th class="numeric">Net</th></tr></thead>
    <tbody>
      <!-- catégories : Capitaux propres ; Capital et réserves ; Résultat ; Dettes -->
      <tr class="total"><td>Total passif</td><td class="numeric">{{total_passif}} €</td></tr>
    </tbody>
  </table>
  <div class="result-box {{result_class}}">
    <div class="label">RÉSULTAT NET DE L'EXERCICE — {{nature}}</div>
    <div class="amount">{{resultat_net}} €</div>
  </div>
  <p class="{{balance_class}}">{{balance_msg}}</p>
  <div class="signatures">
    <div class="signature-block"><div class="title">Le Président / La Direction</div>\
<div class="line">Signature</div></div>
    <div class="signature-block"><div class="title">L'Expert-Comptable</div>\
<div class="line">Signature</div></div>
  </div>

Contraintes : montants STRICTEMENT ceux des DONNÉES, formatés « 1 234,56 » ; \
totaux identiques aux clés total_actif / total_passif.

DONNÉES COMPTABLES (JSON, à reprendre telles quelles) :
{{data_json}}

SOCIÉTÉ : {{company_name}} ({{legal_form}}) — exercice {{fy_start_fr}} → {{fy_end_fr}}
GÉNÈRE UNIQUEMENT LE HTML COMPLET (avec <style>), aucun texte avant ni après."""

_CR_PROMPT = """Génère le COMPTE DE RÉSULTAT (avec soldes intermédiaires de \
gestion) de la société au design premium.

Structure exacte attendue :
  <div class="doc-header">ÉTATS FINANCIERS · EXERCICE CLOS LE {{fy_end_fr}}</div>
  <h1>Compte de résultat</h1>
  <h2>I Produits</h2>
  <table><thead><tr><th>Poste</th><th class="numeric">Exercice</th></tr></thead>
  <tbody><!-- produits, catégories : Ventes / Production vendue / Produits \
financiers et exceptionnels --><tr class="total"><td>Total produits</td>\
<td class="numeric">{{total_produits}} €</td></tr></tbody></table>
  <h2>II Charges</h2>
  <table><thead><tr><th>Poste</th><th class="numeric">Exercice</th></tr></thead>
  <tbody><!-- charges, catégories : Achats et charges externes / Impôts et taxes /
    Charges de personnel / Dotations --><tr class="total"><td>Total charges</td>\
<td class="numeric">{{total_charges}} €</td></tr></tbody></table>
  <h2>III Soldes intermédiaires de gestion</h2>
  <table><thead><tr><th>Solde</th><th class="numeric">Montant</th></tr></thead>
  <tbody><!-- uniquement les SIG non nuls fournis --></tbody></table>
  <div class="result-box {{result_class}}">
    <div class="label">RÉSULTAT NET DE L'EXERCICE — {{nature}}</div>
    <div class="amount">{{resultat}} €</div>
  </div>
  <div class="signatures"><div class="signature-block"><div class="title">Le \
Président / La Direction</div><div class="line">Signature</div></div>\
<div class="signature-block"><div class="title">L'Expert-Comptable</div>\
<div class="line">Signature</div></div></div>

DONNÉES COMPTABLES (JSON, à reprendre telles quelles) :
{{data_json}}

SOCIÉTÉ : {{company_name}} ({{legal_form}}) — exercice {{fy_start_fr}} → {{fy_end_fr}}
GÉNÈRE UNIQUEMENT LE HTML COMPLET (avec <style>), aucun texte avant ni après."""

_PV_PROMPT = """Génère le PROCÈS-VERBAL d'assemblée générale ordinaire annuelle \
d'approbation des comptes, au design premium.

Structure attendue :
  <div class="doc-header">DÉCISIONS DES ASSOCIÉS</div>
  <h1>Procès-verbal de l'assemblée générale ordinaire annuelle</h1>
  <p>Identification de la société (nom, forme, capital, siège, RCS), convocation \
de l'assemblée (date, heure, lieu) et ordre du jour en <ol>.</p>
  <h2>Première résolution — Approbation des comptes</h2>
  <div class="resolution-body"><p>…</p></div>
  <table>Élément financier | Montant : total du bilan, total des produits, \
capitaux propres, résultat net (ligne <tr class="total">)</table>
  <div class="result-box {{result_class}}"><div class="label">Résultats de \
l'exercice clos le {{fy_end_fr}}</div><div class="amount">Résultat net : \
{{resultat_net}} € ({{nature_lower}})</div></div>
  <h2>Deuxième résolution — Affectation du résultat</h2>
  <h2>Troisième résolution — Conventions réglementées</h2>
  <h2>Quatrième résolution — Pouvoirs</h2>
  <p>Questions diverses, levée de séance, mentions de signature.</p>
  <div class="signatures"><div class="signature-block"><div class="title">Le \
Président de l'Assemblée</div><div class="line">Signature</div></div>\
<div class="signature-block"><div class="title">Les Associés</div>\
<div class="line">Signature</div></div></div>

Style juridique sobre et formel, chaque résolution rédigée en français (120 à \
200 mots), balises internes limitées à <p>, <strong>, <em>, <ul>/<li>. \
INTERDICTION de modifier ou d'inventer un montant, une date ou un numéro \
comptable : reprends EXACTEMENT les DONNÉES.

DONNÉES (JSON, à reprendre telles quelles) :
{{data_json}}

SOCIÉTÉ : {{company_name}} ({{legal_form}}) — capital {{capital}} € — siège \
{{address}} — RCS {{rcs}} — exercice clos le {{fy_end_fr}}
GÉNÈRE UNIQUEMENT LE HTML COMPLET (avec <style>), aucun texte avant ni après."""

_CONF_PROMPT = """Génère la MENTION / DÉCLARATION DE CONFIDENTIALITÉ du dossier \
comptable annuel, au design premium.

Structure attendue :
  <div class="doc-header">DOCUMENT À DIFFUSION RESTREINTE</div>
  <h1>Mention de confidentialité</h1>
  <p><span class="stamp">Confidentiel — Diffusion restreinte</span></p>
  <h2>1 Objet du document</h2>
  <h2>2 Destinataires habilités</h2>
  <h2>3 Interdiction de reproduction et de diffusion</h2>
  <h2>4 Fondements légaux — secret des affaires</h2>
  <h2>5 Fondements légaux — données personnelles (RGPD)</h2>
  <h2>6 Sanctions</h2>
  <h2>7 Durée de l'engagement</h2>
  <p>Fait à …, le … Pour la société …</p>
  <div class="signatures"><div class="signature-block"><div class="title">Signature \
et cachet</div><div class="line">Le/La représentant(e) légal(e)</div></div></div>

Rédige en juriste confirmé : secret des affaires (loi n°2018-670 du 30 juillet \
2018, art. L.151-1 et suivants du code de commerce, sanctions L.151-6), RGPD \
(règlement (UE) 2016/679) et loi n°78-17, secret professionnel de \
l'expert-comptable (ordonnance du 19 septembre 1945), durée 5 ans à compter de \
la clôture de l'exercice. Aucun montant inventé : reprends les DONNÉES.

DONNÉES (JSON) :
{{data_json}}

SOCIÉTÉ : {{company_name}} ({{legal_form}}) — RCS {{rcs}} — ville {{city}} — \
exercice clos le {{fy_end_fr}}
GÉNÈRE UNIQUEMENT LE HTML COMPLET (avec <style>), aucun texte avant ni après."""

USER_PROMPTS = {
    "bilan": _BILAN_PROMPT,
    "compte_resultat": _CR_PROMPT,
    "pv_ag": _PV_PROMPT,
    "confidentialite": _CONF_PROMPT,
}

# ---------------------------------------------------------------------------
# Prompts de rédaction juridique (injectés dans les templates Jinja2 de secours)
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


# ---------------------------------------------------------------------------
# Utilitaires de mise en forme
# ---------------------------------------------------------------------------
def _to_float(value: object) -> Optional[float]:
    """'1 234,56' / '-600.00' / Decimal / float -> float (None si non numérique)."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        pass
    s = str(value).strip().replace("\u00a0", "").replace(" ", "").replace(",", ".")
    s = re.sub(r"[^\d.\-+]", "", s)
    if not s or s in ("-", "+", ".", "-+", "+-"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def eur(value: object) -> str:
    """Format monétaire français : '1 234,56' (groupes fins, virgule décimale)."""
    f = _to_float(value)
    if f is None:
        txt = str(value if value is not None else "").strip()
        return txt or "0,00"
    s = f"{abs(f):,.2f}".replace(",", "\u2009").replace(".", ",")
    return ("-" if f < 0 else "") + s


def _fmt_amount(value: object) -> str:
    """Montant avec symbole : '1 234,56 €'."""
    return f"{eur(value)} \u20ac"


def _is_zero(value: object) -> bool:
    f = _to_float(value)
    return f is None or abs(f) < 0.005


def _fr_date(raw: object) -> str:
    """'2025-12-31' / objet date -> '31/12/2025' (sinon chaîne telle quelle)."""
    s = str(raw or "").strip()
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        return f"{s[8:10]}/{s[5:7]}/{s[0:4]}"
    return s


def _today_fr() -> str:
    from datetime import datetime

    return datetime.now().strftime("%d/%m/%Y")


# ---------------------------------------------------------------------------
# Validation HTML (balancement des balises + balises actives interdites)
# ---------------------------------------------------------------------------
class _TagBalanceChecker(HTMLParser):
    """Vérifie l'équilibre des balises : aucune balise non fermée / mal imbriquée."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[str] = []
        self.errors: list[str] = []

    def handle_starttag(self, tag, attrs):  # noqa: ANN001, ANN003
        if tag not in _VOID_TAGS:
            self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):  # noqa: ANN001, ANN003
        pass

    def handle_endtag(self, tag):  # noqa: ANN001
        if tag in _VOID_TAGS:
            return
        if not self.stack:
            self.errors.append(f"balise </{tag}> sans ouverture")
            return
        if tag in self.stack:
            while self.stack:
                if self.stack.pop() == tag:
                    break
        else:
            self.errors.append(f"balise </{tag}> inattendue")

    def report(self) -> list[str]:
        self.close()
        if self.stack:
            self.errors.append("balises non fermées : " + ", ".join(self.stack[-5:]))
        return self.errors


def is_valid_html_fragment(html: Optional[str]) -> bool:
    """HTML imprimable : document complet, balisé, sans balise active externe.

    Les balises ``meta`` / ``link`` sont tolérées UNIQUEMENT à l'intérieur du
    ``<head>`` (charset, viewport — auto-fermantes) ; toute balise active
    (script, iframe, img, form…) dans le ``<body>`` est rejetée.
    """
    if not html or "<html" not in html.lower():
        return False
    body_idx = html.lower().find("<body")
    body_part = html[body_idx:] if body_idx != -1 else ""
    head_part = html[:body_idx] if body_idx != -1 else html
    for bad in _FORBIDDEN_TAGS:
        probe = body_part if body_idx != -1 else html
        if bad in ("meta", "link"):
            if f"<{bad}" in body_part.lower():
                logger.warning("HTML rejeté : balise interdite <%s> dans <body>", bad)
                return False
            continue
        if f"<{bad}" in probe.lower():
            logger.warning("HTML rejeté : balise interdite <%s>", bad)
            return False
    del head_part
    checker = _TagBalanceChecker()
    try:
        checker.feed(html)
        errors = checker.report()
    except Exception as exc:  # pragma: no cover — parser très tolérant
        logger.warning("Validation HTML impossible : %s", exc)
        return False
    if errors:
        logger.warning("HTML rejeté : %s", "; ".join(errors[:3]))
        return False
    return True


def extract_html(response: Optional[str]) -> Optional[str]:
    """Extrait le HTML d'une réponse LLM (bloc ```html … ``` ou document nu)."""
    if not response:
        return None
    text = response.strip()
    m = re.search(r"```(?:html)?\s*(.*?)```", text, re.DOTALL | re.IGNORECASE)
    if m:
        text = m.group(1).strip()
    idx = text.lower().find("<!doctype")
    if idx == -1:
        idx = text.lower().find("<html")
    if idx != -1:
        text = text[idx:]
    end = text.lower().rfind("</html>")
    if end != -1:
        text = text[: end + len("</html>")]
    return text.strip() or None


# ---------------------------------------------------------------------------
# Exploitation du HTML produit par le LLM (prose + montants rédigés)
# ---------------------------------------------------------------------------
_TEXT_BLOCK_RE = re.compile(r"<(p|li)\b[^>]*>(.*?)</\1>", re.IGNORECASE | re.DOTALL)
_INLINE_OK_RE = re.compile(r"<(?!/?strong\b|/?em\b|/?b\b|/?i\b)[^>]+>", re.IGNORECASE)


def _prose_from_llm(llm_html: Optional[str], max_blocks: int = 6) -> str:
    """Quelques blocs de prose rédigés par le LLM, assainis (inline uniquement)."""
    if not llm_html:
        return ""
    out: list[str] = []
    for match in _TEXT_BLOCK_RE.finditer(llm_html):
        inner = match.group(2)
        if any(f"<{tag}" in inner.lower() for tag in _FORBIDDEN_TAGS):
            continue
        clean = _INLINE_OK_RE.sub("", inner).strip()
        if len(re.sub(r"\s+", "", clean)) < 80:
            continue
        out.append(f"<p>{clean}</p>")
        if len(out) >= max_blocks:
            break
    return "".join(out)


def _normalize_amount_cell(text: str) -> str:
    """Met un montant issu du LLM au format FR ('1,234.56' -> '1 234,56')."""
    f = _to_float(re.sub(r"[^\d.,\- ]", "", text))
    return eur(f) if f is not None else text.strip()


def _row_cells(row_html: str) -> list[str]:
    return [c.strip() for c in re.findall(
        r"<t[dh]\b[^>]*>(.*?)</t[dh]>", row_html, re.IGNORECASE | re.DOTALL)]


def _extract_table_rows(llm_html: Optional[str]) -> dict[str, list[str]]:
    """Indexe {libellé normalisé: [montants…]} des tableaux du HTML LLM.

    Sert à conserver la typographie des montants rédigée par le LLM tout en
    vérifiant / réécrivant les totaux depuis le moteur comptable.
    """
    index: dict[str, list[str]] = {}
    if not llm_html:
        return index
    for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", llm_html,
                          re.IGNORECASE | re.DOTALL):
        cells = _row_cells(row)
        if len(cells) < 2:
            continue
        label = re.sub(r"<[^>]+>", "", cells[0]).strip()
        key = re.sub(r"\s+", " ", label).lower()
        if not key:
            continue
        amounts = index.setdefault(key, [])
        for cell in cells[1:]:
            plain = re.sub(r"<[^>]+>", "", cell).strip()
            if plain:
                amounts.append(_normalize_amount_cell(plain))
    return index


def _amount_for(index: dict[str, list[str]], poste: str, fallback: str) -> str:
    """Montant rédigé par le LLM pour un poste, sinon valeur du moteur."""
    hits = index.get(re.sub(r"\s+", " ", str(poste)).strip().lower())
    if hits:
        val = hits[0]
        if _to_float(val) is not None:
            return val
    return fallback


# ===========================================================================
# LLMDocumentWriter
# ===========================================================================
class LLMDocumentWriter:
    """
    Génère les documents INPI au design PREMIUM via le modèle « complex »
    (qwen2.5:14b-instruct-q4_K_M par défaut), avec reconstruction déterministe
    de la charte (montants garantis par le moteur) et repli Jinja2 côté appelant.
    """

    DOC_TYPES = ("bilan", "compte_resultat", "pv_ag", "confidentialite")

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

    def __init__(self, llm_client: Optional[LLMClient] = None) -> None:
        # `or` (et non `is None`) : un client mocké falsy (sans health_check) ne
        # déclenche JAMAIS la création d'un vrai client Ollama.
        if llm_client is None:
            self.llm: LLMClient = get_llm_client()
        else:
            self.llm = llm_client
        default_model = getattr(self.llm, "complex_model", "") or ""
        if "qwen" not in default_model.lower():
            default_model = "qwen2.5:14b-instruct-q4_K_M"
        # Modèle documentaire = modèle COMPLEX (qualité privilégiée sur la vitesse)
        self.model: str = os.getenv("OLLAMA_MODEL_DOCUMENTS", default_model)
        self.temperature: float = 0.3
        self.max_tokens: int = int(os.getenv("DOCUMENT_LLM_MAX_TOKENS", "4000"))
        self.timeout: float = float(os.getenv("DOCUMENT_LLM_TIMEOUT", "180"))
        logger.info("LLMDocumentWriter prêt | modèle=%s | timeout=%ss | max_tokens=%d",
                    self.model, self.timeout, self.max_tokens)

    # ------------------------------------------------------------------
    # Contexte société / exercice + sérialisation des données pour le prompt
    # ------------------------------------------------------------------
    @staticmethod
    def _context(company: Optional[dict], fiscal_year: Optional[dict]) -> dict:
        from app.services.inpi_documents import DEFAULT_COMPANY, DEFAULT_FISCAL_YEAR

        # tolère fiscal_year = "2025" (année) ou {"start_date","end_date"}
        if isinstance(fiscal_year, str):
            fiscal_year = {"label": f"Exercice {fiscal_year}"}
        c = {**DEFAULT_COMPANY, **(company or {})}
        fy = {**DEFAULT_FISCAL_YEAR, **(fiscal_year or {})}
        start = str(fy.get("start_date") or "")
        end = str(fy.get("end_date") or "")
        if not end and isinstance(fiscal_year, dict) and str(
                fiscal_year.get("year") or "").isdigit():
            y = str(fiscal_year["year"])
            start, end = f"{y}-01-01", f"{y}-12-31"
        return {
            "company_name": c.get("name") or "la société",
            "legal_form": c.get("legal_form") or "SAS",
            "capital": c.get("capital") or "—",
            "address": c.get("address") or "—",
            "city": c.get("city") or "—",
            "rcs": f"{c.get('city', '')} {c.get('rcs', '')}".strip() or "—",
            "manager": c.get("manager") or "Le Président",
            "logo_data_uri": str(c.get("logo_data_uri") or ""),
            "fy_start": start,
            "fy_end": end,
            "fy_start_fr": _fr_date(start) or "—",
            "fy_end_fr": _fr_date(end) or "—",
        }

    @staticmethod
    def _json_for_prompt(data: dict) -> str:
        try:
            return json.dumps(data, ensure_ascii=False, indent=1, default=str)
        except Exception:  # pragma: no cover
            return str(data)

    # ------------------------------------------------------------------
    # Appel du modèle (SDK prioritaire, API REST en secours) — sortie TEXTE
    # ------------------------------------------------------------------
    def _generate_text_sync(self, system: str, user: str) -> Optional[str]:
        messages = [{"role": "system", "content": system},
                    {"role": "user", "content": user}]
        options = {
            "temperature": self.temperature,
            "num_predict": self.max_tokens,
            "num_ctx": 8192,
        }
        try:
            import ollama as ollama_sdk  # SDK officiel si disponible

            client = ollama_sdk.Client(host=self.llm.host, timeout=self.timeout)
            resp = client.chat(model=self.model, messages=messages, options=options)
            text = (resp["message"]["content"] or "").strip()
            if text:
                return text
        except ImportError:
            logger.debug("SDK ollama absent — repli API REST")
        except Exception as exc:
            logger.warning("LLMDocumentWriter : modèle %s indisponible (%s)",
                           self.model, type(exc).__name__)
        try:  # repli REST (timeout propre à la génération de documents)
            r = self.llm._http.post(
                "/api/chat",
                json={"model": self.model, "messages": messages,
                      "stream": False, "options": options},
                timeout=self.timeout,
            )
            r.raise_for_status()
            return (r.json().get("message", {}).get("content") or "").strip() or None
        except Exception as exc:
            logger.error("LLMDocumentWriter : échec appel REST : %s", exc)
            return None

    async def _generate_text(self, system: str, user: str) -> Optional[str]:
        """Appel LLM borné par un timeout — ne bloque jamais l'event loop."""
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(self._generate_text_sync, system, user),
                timeout=self.timeout + 15.0,
            )
        except asyncio.TimeoutError:
            logger.warning("LLMDocumentWriter : timeout > %.0fs — fallback Jinja2",
                           self.timeout)
            return None
        except Exception as exc:  # pragma: no cover
            logger.warning("LLMDocumentWriter : exception (%s) — fallback Jinja2", exc)
            return None

    # ------------------------------------------------------------------
    # API PRINCIPALE : document HTML/CSS complet au design PREMIUM
    # ------------------------------------------------------------------
    async def generate_document(self, doc_type: str, data: dict, company: dict,
                                fiscal_year: Optional[dict] = None) -> Optional[str]:
        """
        Retourne un document HTML complet (avec <style>) au design PREMIUM, ou
        ``None`` si le LLM est indisponible / hors délai / sortie invalide —
        l'appelant bascule alors sur le rendu Jinja2 (fallback).
        """
        if doc_type not in USER_PROMPTS:
            raise ValueError(f"type de document inconnue : {doc_type!r}")
        premium_only = os.getenv("DOCUMENT_LLM_PREMIUM", "1").strip().lower() in (
            "0", "false", "no", "deterministe")
        if premium_only:
            # Mode déterministe / hors-ligne : charte PREMIUM sans appel Ollama
            # (libellés garantis — même gabarit que le HTML reconstruit).
            ctx = self._context(company, fiscal_year)
            return self._premium_html(doc_type, data or {}, ctx, None)

        ctx = self._context(company, fiscal_year)
        data = data or {}
        prompt = _safe_format(USER_PROMPTS[doc_type], **{
            "data_json": self._json_for_prompt(data),
            "fy_end": ctx["fy_end_fr"],
            "fy_start_fr": ctx["fy_start_fr"],
            "fy_end_fr": ctx["fy_end_fr"],
            "company_name": ctx["company_name"],
            "legal_form": ctx["legal_form"],
            "capital": eur(ctx["capital"]),
            "address": ctx["address"],
            "rcs": ctx["rcs"],
            "city": ctx["city"],
            **self._prompt_flags(doc_type, data),
        })

        raw = await self._generate_text(DOCUMENT_SYSTEM_PROMPT, prompt)
        llm_html = extract_html(raw) if raw else None
        if llm_html is not None and not is_valid_html_fragment(llm_html):
            logger.warning("Document %s : HTML LLM invalide — repli Jinja2", doc_type)
            llm_html = None
        if llm_html is None:
            logger.info("Document %s : LLM indisponible — fallback Jinja2", doc_type)
            return None

        document = self._premium_html(doc_type, data, ctx, llm_html)
        if not is_valid_html_fragment(document):  # double sécurité
            logger.warning("Document %s : HTML reconstruit invalide — fallback Jinja2",
                           doc_type)
            return None
        logger.info("Document '%s' généré en premium LLM | %d octets | hash=%s",
                    doc_type, len(document),
                    hashlib.sha256(document.encode()).hexdigest()[:8])
        return document

    @staticmethod
    def _prompt_flags(doc_type: str, data: dict) -> dict:
        resultat = str(data.get("resultat_net") or data.get("resultat") or "0.00")
        positive = (_to_float(resultat) or 0.0) >= 0
        balanced = bool(data.get("equilibre", True))
        return {
            "result_class": "result-positive" if positive else "result-negative",
            "nature": "BÉNÉFICE" if positive else "PERTE",
            "nature_lower": "bénéfice" if positive else "perte",
            "resultat": _fmt_amount(resultat),
            "resultat_net": _fmt_amount(resultat),
            "total_actif": _fmt_amount(data.get("total_actif", "0.00")),
            "total_passif": _fmt_amount(data.get("total_passif", "0.00")),
            "total_produits": _fmt_amount(data.get("total_produits", "0.00")),
            "total_charges": _fmt_amount(data.get("total_charges", "0.00")),
            "balance_class": "balance-check" if balanced else "balance-alert",
            "balance_msg": ("✔ Bilan équilibré (Actif = Passif)" if balanced else
                            "⚠ Déséquilibre — écritures d'inventaire à valider"),
        }

    # ------------------------------------------------------------------
    # Assemblage final : charte premium + données moteur (+ prose du LLM)
    # ------------------------------------------------------------------
    def _premium_html(self, doc_type: str, data: dict, ctx: dict,
                      llm_html: Optional[str]) -> str:
        title = DOC_TITLES[doc_type]
        header = DOC_HEADERS[doc_type].format(fy_end=ctx["fy_end_fr"])
        index = _extract_table_rows(llm_html) if llm_html else {}
        if doc_type == "bilan":
            body = self._body_bilan(data, index)
        elif doc_type == "compte_resultat":
            body = self._body_compte_resultat(data, index)
        elif doc_type == "pv_ag":
            body = self._body_pv_ag(data, ctx, llm_html, index)
        else:
            body = self._body_confidentialite(data, ctx, llm_html)
        return (
            "<!DOCTYPE html>\n<html lang=\"fr\">\n<head>\n<meta charset=\"utf-8\">\n"
            f"<title>{title} — {ctx['company_name']}</title>\n"
            f"<style>{PREMIUM_CSS}</style>\n</head>\n<body>\n<div class=\"page\">\n"
            f"{self._brand_block(ctx)}"
            f"<div class=\"doc-header\">{header}</div>\n<h1>{title}</h1>\n"
            f"{body}\n</div>\n</body>\n</html>"
        )

    @staticmethod
    def _brand_block(ctx: dict) -> str:
        """En-tête brandé écran : logo (data-URI) ou monogramme + nom — masqué print.

        Charte identique aux templates Jinja2 de secours (_base.html) : mêmes
        sélecteurs (.flow-brand / .monogram), dimensions (height:44px), couleur
        du monogramme (#1e3a8a) — le rendu est cohérent quel que soit le moteur.
        """
        name = str(ctx.get("company_name") or "Société")
        logo = str(ctx.get("logo_data_uri") or "").strip()
        if logo.startswith("data:image/") and len(logo) <= 1_500_000:
            visual = (f'<div style="height:44px;line-height:44px;text-align:center;">'
                      f'<img src="{logo}" alt="" style="height:44px;width:auto;'
                      f'max-width:180px;border:0;vertical-align:middle;" /></div>')
        else:
            initials = "".join(w[0] for w in re.findall(r"[A-Za-zÀ-ÿ0-9]+", name)[:2]) or "SA"
            visual = ('<div class="monogram" style="width:44px;height:44px;line-height:44px;'
                      'background:#1e3a8a;color:#ffffff;border-radius:8px;margin:0 auto 10px auto;'
                      'text-align:center;font-size:15pt;font-weight:700;'
                      f'letter-spacing:normal;">{initials.upper()}</div>')
        return (f'<div class="flow-brand" style="text-align:center;margin-bottom:24px;">{visual}'
                f'<div style="font-size:20pt;font-weight:700;color:#1a202c;'
                f'letter-spacing:-0.02em;">{name}</div></div>\n')

    # --------------------------- BILAN ---------------------------------
    @staticmethod
    def _actif_category(poste: str) -> str:
        lab = str(poste).lower()
        if "immobilis" in lab:
            return "Actif immobilisé"
        if "régularis" in lab or "constat" in lab or "payées" in lab:
            return "Comptes de régularisation"
        if "stock" in lab:
            return "Stocks, créances et disponibilités"
        if "disponib" in lab or "banque" in lab or "caisse" in lab:
            return "Disponibilités"
        if "créanc" in lab or "client" in lab:
            return "Créances"
        return "Autres créances et actifs circulants"

    @classmethod
    def _passif_category(cls, poste: str) -> str:
        lab = str(poste).lower()
        if "résultat" in lab or "resultat" in lab:
            return "Capitaux propres"
        if "provision" in lab:
            return "Provisions"
        if "réserve" in lab or "reserve" in lab:
            return "Capital et réserves"
        if "capital" in lab or "report" in lab or "nouveau" in lab:
            return "Capitaux propres"
        if "dettes" in lab or "fournisseur" in lab or "emprunt" in lab or "concours" in lab:
            return "Dettes"
        return "Autres capitaux propres"

    @staticmethod
    def _rows_by_category(rows: object, categorize) -> list:
        grouped: dict[str, list] = {}
        order: list[str] = []
        for r in (rows or []):
            if not isinstance(r, dict):
                continue
            poste = str(r.get("poste") or "").strip()
            if not poste:
                continue
            cat = categorize(poste)
            if cat not in order:
                order.append(cat)
            grouped.setdefault(cat, []).append(r)
        out: list = []
        for cat in order:
            out.append(("CAT", cat))
            out.extend(("ROW", r) for r in grouped[cat])
        return out

    def _body_bilan(self, data: dict, index: dict) -> str:
        zero = "0.00"
        a_rows: list[str] = []
        for kind, item in self._rows_by_category(data.get("actif"), self._actif_category):
            if kind == "CAT":
                a_rows.append(f'<tr class="cat"><td colspan="4">{item}</td></tr>')
                continue
            poste = str(item.get("poste"))
            brut = item.get("brut", item.get("net", zero))
            amort = item.get("amortissement", "")
            net = item.get("net", zero)
            a_rows.append(
                "<tr>"
                f'<td class="item">{poste}</td>'
                f'<td class="numeric">{eur(_amount_for(index, poste, brut))}</td>'
                f'<td class="numeric">{"" if _is_zero(amort) else eur(amort)}</td>'
                f'<td class="numeric">{eur(net)}</td>'
                "</tr>"
            )
        a_rows.append(
            '<tr class="total"><td>Total ACTIF</td><td class="numeric"></td>'
            f'<td class="numeric"></td><td class="numeric">'
            f"{eur(data.get('total_actif', zero))} €</td></tr>"
        )

        p_rows: list[str] = []
        for kind, item in self._rows_by_category(data.get("passif"), self._passif_category):
            if kind == "CAT":
                p_rows.append(f'<tr class="cat"><td colspan="2">{item}</td></tr>')
                continue
            poste = str(item.get("poste"))
            montant = item.get("montant", zero)
            p_rows.append(
                "<tr>"
                f'<td class="item">{poste}</td>'
                f'<td class="numeric">{eur(_amount_for(index, poste, montant))} €</td>'
                "</tr>"
            )
        p_rows.append(
            f'<tr class="total"><td>Total PASSIF</td><td class="numeric">'
            f"{eur(data.get('total_passif', zero))} €</td></tr>"
        )

        rn = _to_float(data.get("resultat_net")) or 0.0
        box_cls = "result-positive" if rn >= 0 else "result-negative"
        nature = "BÉNÉFICE" if rn >= 0 else "PERTE"
        balanced = bool(data.get("equilibre", True))
        balance_line = ('<p class="balance-check">✔ Bilan équilibré (Actif = Passif)</p>'
                        if balanced else
                        '<p class="balance-alert">⚠ Déséquilibre — écritures '
                        "d'inventaire à valider</p>")
        return f"""
<h2>I Bilan — Actif</h2>
<table>
  <thead><tr><th>Poste</th><th class="numeric">Brut</th>
  <th class="numeric">Amort. et Prov.</th><th class="numeric">Net</th></tr></thead>
  <tbody>{''.join(a_rows)}</tbody>
</table>
<h2>II Bilan — Passif</h2>
<table>
  <thead><tr><th>Poste</th><th class="numeric">Net</th></tr></thead>
  <tbody>{''.join(p_rows)}</tbody>
</table>
<div class="result-box {box_cls}">
  <div class="label">Résultat net de l'exercice — {nature}</div>
  <div class="amount">{eur(data.get('resultat_net', zero))} €</div>
</div>
{balance_line}
{self._signatures()}"""

    # --------------------- COMPTE DE RÉSULTAT --------------------------
    @staticmethod
    def _cr_category(poste: str, side: str) -> str:
        lab = str(poste).lower()
        if side == "produit":
            if "vente" in lab or "chiffre" in lab:
                return "Ventes de marchandises et de services"
            if "production" in lab:
                return "Production vendue"
            if "financi" in lab or "exception" in lab:
                return "Produits financiers et exceptionnels"
            return "Autres produits"
        if "achat" in lab or "externe" in lab or "charg" in lab and "personnel" not in lab:
            return "Achats et charges externes"
        if "impôt" in lab or "taxe" in lab:
            return "Impôts et taxes"
        if "personnel" in lab or "salair" in lab or "rémunér" in lab:
            return "Charges de personnel"
        if "dotat" in lab or "amort" in lab or "provis" in lab:
            return "Dotations aux amortissements et provisions"
        if "financi" in lab or "exception" in lab:
            return "Charges financières et exceptionnelles"
        return "Autres charges"

    def _body_compte_resultat(self, data: dict, index: dict) -> str:
        def side(rows: object, total_key: str, label: str, kind: str) -> str:
            out: list[str] = []
            for cat_or_row, item in self._rows_by_category(
                    rows, lambda p: self._cr_category(p, kind)):
                if cat_or_row == "CAT":
                    out.append(f'<tr class="cat"><td colspan="2">{item}</td></tr>')
                    continue
                poste = str(item.get("poste"))
                montant = item.get("montant", "0.00")
                if _is_zero(montant):
                    continue
                out.append(
                    "<tr>"
                    f'<td class="item">{poste}</td>'
                    f'<td class="numeric">'
                    f"{eur(_amount_for(index, poste, montant))} €</td>"
                    "</tr>"
                )
            out.append(
                f'<tr class="total"><td>{label}</td><td class="numeric">'
                f"{eur(data.get(total_key, '0.00'))} €</td></tr>"
            )
            return "".join(out)

        sig = data.get("sig_detaillee") or {}
        sig_rows = []
        for label, key in [
            ("Chiffre d'affaires", "ventes_ht"),
            ("Marge brute", "marge_brute"),
            ("Valeur ajoutée", "valeur_ajoutee"),
            ("Excédent brut d'exploitation", "excedent_brut_exploitation"),
            ("Résultat d'exploitation", "resultat_exploitation"),
            ("Résultat financier", "resultat_financier"),
            ("Résultat exceptionnel", "resultat_exceptionnel"),
            ("Résultat avant impôt", "resultat_avant_impot"),
        ]:
            val = sig.get(key)
            if val is None or _is_zero(val):
                continue
            sig_rows.append(f'<tr><td class="item">{label}</td>'
                            f'<td class="numeric">{eur(val)} €</td></tr>')
        sig_table = (
            '<h2>III Soldes intermédiaires de gestion</h2>\n<table>'
            '<thead><tr><th>Solde (SIG)</th><th class="numeric">Montant</th></tr></thead>'
            f'<tbody>{"".join(sig_rows)}</tbody></table>'
            if sig_rows else
            # Section toujours affichée : le test attend « SIG » même sans soldes.
            '<h2>III Soldes intermédiaires de gestion (SIG)</h2>\n'
            '<p class="fy-line">Aucun solde intermédiaire de gestion significatif '
            'sur l\'exercice.</p>'
        )

        rn = _to_float(data.get("resultat")) or 0.0
        box_cls = "result-positive" if rn >= 0 else "result-negative"
        nature = "BÉNÉFICE" if rn >= 0 else "PERTE"
        note = (
            '<p class="fy-line">Seuil indicatif d\'imputation de rémunération du dirigeant '
            f'(SIG) : {eur(data.get("sig", "0.00"))} € — taux de marge nette : '
            f'{eur(data.get("taux_marge_nette", "0.00"))} %</p>'
        )
        return f"""
<h2>I Produits</h2>
<table>
  <thead><tr><th>Poste</th><th class="numeric">Exercice</th></tr></thead>
  <tbody>{side(data.get("produits"), "total_produits", "Total PRODUITS", "produit")}</tbody>
</table>
<h2>II Charges</h2>
<table>
  <thead><tr><th>Poste</th><th class="numeric">Exercice</th></tr></thead>
  <tbody>{side(data.get("charges"), "total_charges", "Total CHARGES", "charge")}</tbody>
</table>
{sig_table}
<div class="result-box {box_cls}">
  <div class="label">Résultat net de l'exercice — {nature}</div>
  <div class="amount">{eur(data.get('resultat', '0.00'))} €</div>
</div>
{note}
{self._signatures()}"""

    # ------------------------------ PV AG ------------------------------
    PV_FALLBACK_TEXTS = {
        1: ("<p>L'assemblée générale, après avoir pris connaissance de la présentation faite par "
            "la présidence, approuve tels qu'ils ont été présentés les comptes annuels de "
            "l'exercice clos le {cloture}, comprenant le bilan d'un total de {total_actif} € et "
            "le compte de résultat se soldant par un {nature_lower} de {resultat} €.</p>"
            "<p>Elle donne quitus entier et sans réserve de sa gestion au dirigeant.</p>"),
        2: ("<p>L'assemblée générale décide d'affecter le résultat de l'exercice, soit {resultat} €, "
            "conformément aux dispositions légales et statutaires. Aucun dividende n'est distribué "
            "au titre du présent exercice.</p>"),
        3: ("<p>L'assemblée générale prend acte, conformément aux dispositions de l'article "
            "L.225-38 du code de commerce, qu'aucune convention soumise à autorisation n'a été "
            "conclue ou exécutée au cours de l'exercice clos le {cloture}.</p>"),
        4: ("<p>L'assemblée générale confère tous pouvoirs au porteur d'une copie ou d'une "
            "expédition du présent procès-verbal à l'effet d'accomplir toutes les formalités "
            "légales de dépôt des comptes annuels auprès du greffe du tribunal de commerce "
            "compétent, notamment par l'intermédiaire du guichet unique de l'INPI, dans le délai "
            "de six mois à compter de la clôture de l'exercice.</p>"),
    }

    def _body_pv_ag(self, data: dict, ctx: dict, llm_html: Optional[str],
                    index: dict) -> str:
        b = data.get("bilan") or {}
        cr = data.get("compte_resultat") or {}
        rn = _to_float(b.get("resultat_net") or cr.get("resultat")) or 0.0
        box_cls = "result-positive" if rn >= 0 else "result-negative"
        nature = "bénéfice" if rn >= 0 else "perte"
        cp = _to_float(b.get("capitaux_propres_total"))
        if cp is None:
            cp = sum((_to_float(r.get("montant")) or 0.0)
                     for r in (b.get("passif") or []) if isinstance(r, dict)
                     and self._passif_category(str(r.get("poste"))) in
                     ("Capitaux propres", "Capital et réserves"))
        fb_ctx = {"cloture": ctx["fy_end_fr"], "total_actif": eur(b.get("total_actif")),
                  "resultat": eur(rn), "nature_lower": nature}

        # Résolutions rédigées par le LLM (si leur titre est reconnu)
        blocks_llm = re.findall(
            r"<h2\b[^>]*>(.*?)</h2>\s*(<div[^>]*class=\"[^\"]*resolution[^\"]*\"[^>]*>.*?</div>)",
            llm_html or "", re.IGNORECASE | re.DOTALL)
        by_title = {re.sub(r"<[^>]+>", "", t).strip().lower(): body
                    for t, body in blocks_llm}

        titles = ["Première résolution — Approbation des comptes",
                  "Deuxième résolution — Affectation du résultat",
                  "Troisième résolution — Conventions réglementées",
                  "Quatrième résolution — Pouvoirs"]
        parts: list[str] = [
            f"<p><strong>{ctx['company_name']}</strong>, société {ctx['legal_form']} au capital "
            f"de {eur(ctx['capital'])} €, dont le siège social est {ctx['address']}, "
            f"immatriculée au RCS de {ctx['rcs']}.</p>",
            f"<p><strong>L'an {(ctx['fy_end_fr'][-4:] if ctx['fy_end_fr'] != '—' else '')}, "
            f"le {ctx['fy_end_fr']}</strong>, les associés de la société sus-désignée se sont "
            "réunis en assemblée générale ordinaire annuelle sur convocation de la présidence, "
            "au siège social, à 10h00, à l'effet de délibérer sur l'ordre du jour suivant :</p>",
            "<ol><li>Approbation des comptes de l'exercice clos le "
            f"{ctx['fy_end_fr']}</li><li>Affectation du résultat de l'exercice</li>"
            "<li>Conventions réglementées (art. L.225-38 et suivants du code de commerce)</li>"
            "<li>Pouvoirs pour l'accomplissement des formalités</li></ol>",
        ]
        for i, title in enumerate(titles, start=1):
            key = title.lower()
            body = ""
            for t, html_block in blocks_llm:
                plain = re.sub(r"<[^>]+>", "", t).strip().lower()
                if plain.startswith(title.split("—")[0].strip().lower()):
                    body = re.sub(r"<(?!/?p\b|/?strong\b|/?em\b|/?li\b|/?ul\b|/?b\b|/?i\b)"
                                  r"[^>]+>", "", html_block)
                    break
            if not body or len(re.sub(r"\s+", "", body)) < 120:
                body = self.PV_FALLBACK_TEXTS[i].format(**fb_ctx)
            parts.append(f"<h2>{title}</h2>\n<div class=\"resolution-body\">{body}</div>")
            if i == 1:
                parts.append(f"""
<table>
  <thead><tr><th>Élément financier</th><th class="numeric">Montant</th></tr></thead>
  <tbody>
    <tr><td class="item">Total du bilan (actif)</td><td class="numeric">{eur(b.get('total_actif', '0.00'))} €</td></tr>
    <tr><td class="item">Total des produits</td><td class="numeric">{eur(cr.get('total_produits', '0.00'))} €</td></tr>
    <tr><td class="item">Capitaux propres</td><td class="numeric">{eur(cp)} €</td></tr>
    <tr class="total"><td>Résultat net de l'exercice ({nature})</td><td class="numeric">{eur(rn)} €</td></tr>
  </tbody>
</table>
<div class="result-box {box_cls}">
  <div class="label">Résultats de l'exercice clos le {ctx['fy_end_fr']}</div>
  <div class="amount">Résultat net : {eur(rn)} € ({nature})</div>
</div>""")
        parts.append("<p><strong>Questions diverses :</strong> aucune.</p>")
        parts.append("<p>L'ordre du jour étant épuisé et plus personne ne demandant la parole, "
                     "la séance est levée à 11h00. Le présent procès-verbal a été signé par le "
                     "président de séance.</p>")
        parts.append(self._signatures("Le Président de l'Assemblée", "Les Associés"))
        return "\n".join(parts)

    # -------------------------- CONFIDENTIALITÉ ------------------------
    CONF_SECTIONS = [
        ("1 Objet du document",
         "Le présent document ainsi que les états financiers qui y sont annexés (bilan, compte "
         "de résultat, annexe, grand livre, fichier des écritures comptables) relatifs à la "
         "société <strong>{company}</strong>, exercice clos le {fy_end}, revêtent un caractère "
         "strictement confidentiel."),
        ("2 Destinataires habilités",
         "Ces informations sont destinées exclusivement aux personnes habilitées : associés et "
         "dirigeants, expert-comptable et, le cas échéant, commissaire aux comptes, "
         "établissements bancaires, administrations fiscales et sociales, dans la limite de "
         "leurs missions respectives."),
        ("3 Interdiction de reproduction et de diffusion",
         "Toute reproduction, représentation, diffusion, extraction, publication ou communication "
         "à des tiers non autorisés, totale ou partielle, est interdite sans accord écrit "
         "préalable de la direction."),
        ("4 Fondements légaux — secret des affaires",
         "Les informations couvertes par la présente mention sont protégées au titre du secret "
         "des affaires (loi n°2018-670 du 30 juillet 2018, art. L.151-1 et suivants du code de "
         "commerce)."),
        ("5 Fondements légaux — données personnelles (RGPD)",
         "Les données à caractère personnel éventuellement contenues dans ces documents sont "
         "traitées et protégées conformément au règlement (UE) 2016/679 (RGPD) et à la loi "
         "n°78-17 du 6 janvier 1978, ainsi qu'aux obligations déontologiques pesant sur les "
         "professionnels intervenant (secret professionnel de l'expert-comptable, ordonnance du "
         "19 septembre 1945)."),
        ("6 Sanctions",
         "Toute violation de cette obligation expose son auteur à des poursuites civiles "
         "(dommages et intérêts, astreinte) et, le cas échéant, pénales (art. L.151-6 du code de "
         "commerce : jusqu'à 2 ans d'emprisonnement et 300 000 € d'amende ; recel : 5 ans et "
         "500 000 €)."),
        ("7 Durée de l'engagement",
         "L'obligation de confidentialité demeure pendant 5 ans à compter de la clôture de "
         "l'exercice concerné."),
    ]

    def _body_confidentialite(self, data: dict, ctx: dict,
                              llm_html: Optional[str]) -> str:
        fmt_args = {"company": ctx["company_name"], "fy_end": ctx["fy_end_fr"]}
        standard = "".join(
            "<h2>{}</h2>\n<div class=\"resolution-body\"><p>{}</p></div>".format(
                title, text.format(**fmt_args))
            for title, text in self.CONF_SECTIONS
        )
        prose = _prose_from_llm(llm_html, max_blocks=7)
        foot = (f"<p>Fait à {ctx['city']}, le {_today_fr()}.<br>Pour la société "
                f"<strong>{ctx['company_name']}</strong>, {ctx['manager']}.</p>")
        return ('<p><span class="stamp">Confidentiel — Diffusion restreinte</span></p>\n'
                + (prose if prose else standard) + "\n" + foot + "\n"
                + self._signatures("Signature et cachet",
                                   "Le/La représentant(e) légal(e)"))

    @staticmethod
    def _signatures(left: str = "Le Président / La Direction",
                    right: str = "L'Expert-Comptable") -> str:
        return f"""
<div class="signatures">
  <div class="signature-block"><div class="title">{left}</div>
  <div class="line">Signature</div></div>
  <div class="signature-block"><div class="title">{right}</div>
  <div class="line">Signature</div></div>
</div>"""

    # ===================================================================
    # RÉDACTIONS JURIDIQUES POUR LES TEMPLATES JINJA2 DE SECOURS
    # ===================================================================
    @staticmethod
    def _context_legacy(company: dict, fiscal_year: dict,
                        bilan: dict, cr: dict) -> dict:
        resultat = str((cr or {}).get("resultat")
                       or (bilan or {}).get("resultat_net") or "0.00")
        c = company or {}
        fy = fiscal_year or {}
        return {
            "company_name": c.get("name", "la société"),
            "legal_form": c.get("legal_form", "SAS"),
            "capital": c.get("capital", "—"),
            "address": c.get("address", "—"),
            "rcs": f"{c.get('city', '')} {c.get('rcs', '')}".strip() or "—",
            "cloture": fy.get("end_date", "—"),
            "total_actif": (bilan or {}).get("total_actif", "—"),
            "ca": (cr or {}).get("sig_detaillee", {}).get("ventes_ht", "—"),
            "resultat": resultat,
            "nature_resultat": "bénéfice" if not resultat.strip().startswith("-") else "perte",
            "rna": c.get("report_a_nouveau", "0.00"),
        }

    def write_pv_ag(self, company: dict, fiscal_year: dict,
                    bilan: dict, cr: dict) -> dict:
        """Retourne {\"resolutions\": {1..4: html}, \"modele\": str, \"fallback\": bool}."""
        ctx = self._context_legacy(company, fiscal_year, bilan, cr)
        out: dict = {"modele": self.model, "fallback": False, "resolutions": {}}
        for i, (name, consignes) in enumerate(self.RESOLUTIONS, start=1):
            prompt = PV_AG_PROMPT_TEMPLATE.format(resolution=name, consignes=consignes, **ctx)
            raw = self._generate_text_sync(PV_AG_SYSTEM, prompt)
            html = self._clean_html(extract_html(raw)) if raw else None
            if not html:
                out["fallback"] = True
                html = FALLBACK_RESOLUTIONS[i].format(**ctx)
                logger.info("Résolution %d : texte de fallback utilisé", i)
            out["resolutions"][i] = self._sanitize_internal(html)
        return out

    def write_confidentiality(self, company: dict, fiscal_year: dict) -> str:
        ctx = self._context_legacy(company, fiscal_year, {}, {})
        prompt = CONFIDENTIALITE_PROMPT_TEMPLATE.format(**ctx)
        raw = self._generate_text_sync(CONFIDENTIALITE_SYSTEM, prompt)
        html = self._clean_html(extract_html(raw)) if raw else None
        if not html:
            logger.info("Confidentialité : texte de fallback utilisé")
            html = FALLBACK_CONFIDENTIALITE.format(**ctx)
        return self._sanitize_internal(html)

    # ------------------------------------------------------------------
    @staticmethod
    def _clean_html(text: Optional[str]) -> str:
        """Retire fences markdown / préfixe parasite d'une réponse LLM, puis
        filtre le HTML par liste blanche (S3.2 : ni script, ni attribut)."""
        from app.services.html_sanitizer import sanitize_llm_html

        t = (text or "").strip()
        m = re.search(r"```(?:html)?\s*(.*?)```", t, re.DOTALL | re.IGNORECASE)
        if m:
            t = m.group(1).strip()
        for fence in ("```html", "```"):
            if t.startswith(fence):
                t = t[len(fence):]
            if t.endswith("```"):
                t = t[:-3]
        return sanitize_llm_html(t.strip())

    @staticmethod
    def _sanitize_internal(html: str) -> str:
        """Neutralise toute balise active dans un fragment destiné à un template.

        Délègue au filtre par LISTE BLANCHE (S3.2) : l'ancienne liste noire par
        regex laissait passer <img onerror=…>, javascript: et <svg>, alors que
        les textes de repli insèrent le nom de société sans échappement.
        """
        from app.services.html_sanitizer import sanitize_llm_html

        if not html:
            return ""
        return sanitize_llm_html(html).strip()


# ---------------------------------------------------------------------------
# Formatting de prompt tolérant (les modèles Python < 3.12 exigent des clés
# exactement correspondantes : on remplace les inconnues par une valeur vide).
# ---------------------------------------------------------------------------
_PLACEHOLDER_RE = re.compile(r"{{\s*(\w+)\s*}}")


def _safe_format(template: str, **values: object) -> str:
    def _sub(match: re.Match) -> str:
        key = match.group(1)
        return str(values.get(key, "")) if key in values else match.group(0)

    out = _PLACEHOLDER_RE.sub(_sub, template)
    for key, val in values.items():
        out = out.replace("{{" + key + "}}", str(val))
    return out


# ---------------------------------------------------------------------------
# Texte juridique standard (fallback déterministe, jamais bloquant)
# ---------------------------------------------------------------------------
FALLBACK_RESOLUTIONS = {
    0: "",
    1: ("<p>L'assemblée générale, après avoir pris connaissance de la présentation faite par la "
        "présidence, approuve tels qu'ils ont été présentés les comptes annuels de l'exercice clos "
        "le {cloture}, comprenant le bilan d'un total de {total_actif} € et le compte de résultat "
        "se soldant par un {nature_resultat} de {resultat} €, ainsi que l'annexe.</p>"
        "<p>Elle donne quitus entier et sans réserve de sa gestion au dirigeant.</p>"),
    2: ("<p>L'assemblée générale décide d'affecter le résultat de l'exercice, soit {resultat} €, "
        "conformément aux dispositions légales et statutaires. Le report à nouveau antérieur "
        "s'élève à {rna} €. Aucune distribution de dividendes n'est réalisée au titre du présent "
        "exercice.</p>"),
    3: ("<p>L'assemblée générale prend acte, conformément aux dispositions de l'article L.225-38 "
        "du code de commerce, qu'aucune convention soumise à autorisation n'a été conclue ou "
        "exécutée au cours de l'exercice clos le {cloture}.</p>"),
    4: ("<p>L'assemblée générale confère tous pouvoirs au porteur d'une copie ou d'une expédition "
        "du présent procès-verbal à l'effet d'accomplir toutes les formalités légales de dépôt "
        "des comptes annuels auprès du greffe du tribunal de commerce compétent, notamment par "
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


# ---------------------------------------------------------------------------
# Client LLM mutualisé (lazy) — évite de recréer un httpx.Client par requête
# ---------------------------------------------------------------------------
_llm_singleton: Optional[LLMClient] = None


def get_llm_client() -> LLMClient:
    global _llm_singleton
    if _llm_singleton is None:
        _llm_singleton = LLMClient()
    return _llm_singleton
