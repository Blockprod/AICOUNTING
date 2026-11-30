"""
AICOUNTING - Prompts LLM pour la classification comptable française (PCG)
=========================================================================
Prompts optimisés pour les petits modèles locaux (7B-14B) exécutés via Ollama :
    - Structure stricte JSON (parseable)
    - Few-shot learning avec des libellés bancaires réels français
    - Références aux classes de comptes du Plan Comptable Général (PCG,
      règlement ANC 2014-03)

Variables d'environnement utilisées :
    PROMPT_CONFIDENCE_THRESHOLD  (défaut : 0.90)
"""

from __future__ import annotations

import json
import os

# ---------------------------------------------------------------------------
# Seuil de confiance (utilisé par le classifier pour needs_review)
# ---------------------------------------------------------------------------
CONFIDENCE_THRESHOLD: float = float(os.getenv("PROMPT_CONFIDENCE_THRESHOLD", "0.90"))

# ---------------------------------------------------------------------------
# Abrégé du PCG — classes pertinentes pour un relevé bancaire de PME française
# ---------------------------------------------------------------------------
PCG_REFERENCE: str = """
CLASSES DE COMPTES DU PCG (Plan Comptable Général — règlement ANC 2014-03) :

Classe 1 — Comptes de capitaux
  101 Capital, 1068 Autres réserves, 164 Emprunts auprès des établissements de crédit,
  165 Dépôts et cautionnements reçus, 108 Compte de l'exploitant (entreprise individuelle)

Classe 2 — Immobilisations
  205 Logiciels et licences, 207 Fonds commerciaux, 213 Constructions,
  215 Installations techniques/machinages, 218 Matériel et mobilier de bureau,
  2183 Matériel de bureau et informatique, 2184 Mobilier, 2188 Agencements et aménagements

Classe 3 — Stocks
  301 Marchandises disponibles, 371 Stocks de matières premières, 372 Stocks de fournitures

Classe 4 — Tiers (bilan)
  401 Fournisseurs, 409 Fournisseurs débiteurs — avances/acomptes,
  411 Clients, 419 Clients créditeurs (avances reçues),
  421 Personnel — rémunérations dues, 427 Personnel — avances et acomptes,
  431 URSSAF (cotisations de sécurité sociale), 437 Autres organismes sociaux (AGIRC-ARRCO, France Travail),
  444 État — impôt sur les bénéfices (IS),
  445 État — TVA (44551 TVA à décaisser, 44566 TVA déductible sur autres biens/services, 44571 TVA collectée),
  447 Autres impôts, taxes et versements assimilés (CFE, taxes diverses),
  448 Charges à payer et produits à recevoir (486 charges constatées d'avance via classe 48),
  468 Divers créanciers/débiteurs divers,
  486 Charges constatées d'avance, 487 Produits constatés d'avance

Classe 5 — Financiers (banque/caisse)
  512 Banque (compte courant), 514 Chèques postaux, 515 Valeurs mobilières de placement,
  530 Caisse, 581 Virements internes (mouvements entre comptes de l'entreprise)

Classe 6 — Charges
  601 Achats stockés de matières premières, 603 Variations de stocks,
  6061 Fournitures non stockables — eau, électricité, gaz (EDF, ENGIE…),
  6063 Fournitures d'entretien et de petit équipement (carburant, entretien),
  6064 Fournitures administratives (papeterie),
  6068 Autres matières et fournitures (divers),
  607 Achats de marchandises (revente en l'état : Amazon, Alibaba, fournisseurs produits…),
  611 Sous-traitance générale,
  612 Redevances locatives (crédit-bail locatif),
  613 Locations (loyer, location matériel, gardiennage),
  615 Entretien et réparations,
  616 Primes d'assurance (MAAF, MAIF, AXA, ALLIANZ…),
  617 Publicité (Google Ads, Facebook Ads), 618 Documentation / frais de colloques,
  619 Déplacements, missions et réceptions (SNCF, Uber, hôtels, restaurants d'affaires…),
  621 Personnel extérieur à l'entreprise (intérim : ADECCO, RANDSTAD),
  622 Rémunérations d'intermédiaires et honoraires (expert-comptable, avocat, notaire),
  623 Frais de commissions et courtages sur ventes,
  625 Frais de télécommunications (FREE, ORANGE, SFR, BOUYGUES — téléphonie/internet),
  626 Frais postaux et de télécommunications (LA POSTE, Colissimo, affranchissement),
  627 Services bancaires et assimilés (frais de tenue de compte, cotisation CB, virements),
  631 Impôts et taxes (CFE si plan analytique, contributions directes),
  633 Impôts, taxes et versements assimilés sur rémunérations (formation, apprentissage),
  635 Autres impôts et taxes (TVS, taxes diverses),
  637 Autres charges de personnel (remboursements notes de frais),
  641 Rémunérations du personnel (salaires bruts — le paiement transite par 421),
  645 Charges de sécurité sociale et de prévoyance (le paiement transite par 431/437),
  651 Redevances pour concessions, brevets, licences (abonnements SAAS : Adobe, Microsoft 365, Canva…),
  658 Charges diverses de gestion courante (cotisations CCI, adhésions, syndicats),
  661 Charges d'intérêts (agios, intérêts débiteurs, pénalités de retard bancaire),
  671 Charges exceptionnelles sur opérations de gestion (amendes, pénalités fiscales),
  672 Charges sur exercices antérieurs,
  681 Dotations aux amortissements, 686 Dotations aux provisions financières

Classe 7 — Produits
  701 Ventes de produits finis, 706 Prestations de services (CA clients, Stripe/PayPal encaissé),
  707 Ventes de marchandises, 708 Produits des activités annexes,
  709 Rabais/remises/ristournes accordés,
  741 Subventions d'exploitation, 748 Autres subventions,
  758 Produits divers de gestion courante (remboursements divers),
  762/768 Produits financiers (intérêts créditeurs, escomptes obtenus),
  771 Produits exceptionnels sur opérations de gestion,
  775 Produits des cessions d'immobilisations, 778 Produits exceptionnels divers

RÈGLES DE PRIORITÉ POUR UN RELEVÉ BANCAIRE :
  1. Paiement fournisseur identifiable (marchandise revendue) -> 607 ; si facture connue -> 401.
  2. Abonnement logiciel mensuel (SAAS) -> 651.
  3. Salaire net versé -> débit 421 ; charges sociales payées -> débit 431/437.
  4. Virement interne entre comptes propres ("ALIM COMPTE", "MASSIF") -> 581 (virements internes).
  5. Encaissement client (virement reçu, Stripe/PayPal/HelloAsso) -> 706/707 selon activité, ou 411 si facture identifiée.
  6. Remboursement (assurance, trop-perçu, note de frais) -> 758/768 ou contre-passation du compte de charge concerné.
  7. Frais bancaires -> 627 ; agios/intérêts débiteurs -> 661.
  8. Paiement TVA -> 44551 ; paiement IS -> 444 ; CFE/taxes -> 447 (charge 631/635).
  9. Amendes/pénalités -> 671. Cotisation CCI/adhésion -> 658. Publicité en ligne -> 617.
 10. Achat immobilisé durable (> ~500 € HT : ordinateur, machine, agencement) -> classe 2 (2183, 215, 2188…).
"""

# ---------------------------------------------------------------------------
# Exemples few-shot : libellés bancaires RÉELS -> comptes PCG
# ---------------------------------------------------------------------------
FEW_SHOT_EXAMPLES: list[dict] = [
    {
        "libelle": "CB AMAZON MARKETPLACE 12/03",
        "compte_pcg": "607",
        "libelle_compte": "Achats de marchandises",
        "confidence": 0.92,
        "explication": "Amazon : achat de marchandises destinées à la revente (e-commerce) -> compte 607.",
    },
    {
        "libelle": "VIR URSSAF COTISATIONS SOCIALES PERIOD MENSUELLE",
        "compte_pcg": "431",
        "libelle_compte": "Sécurité sociale",
        "confidence": 0.97,
        "explication": "Paiement des cotisations sociales à l'URSSAF : débit du compte de tiers 431 (charges 645 constatées séparément).",
    },
    {
        "libelle": "PRELEVEMENT EDF ENTREPRISE SA 0421",
        "compte_pcg": "6061",
        "libelle_compte": "Fournitures non stockables - Électricité",
        "confidence": 0.96,
        "explication": "Facture d'électricité EDF : énergie non stockable -> 6061.",
    },
    {
        "libelle": "CB TOTAL ACCESS CARBURANT 15/03",
        "compte_pcg": "6063",
        "libelle_compte": "Fournitures d'entretien et de petit équipement",
        "confidence": 0.88,
        "explication": "Carburant : usage courant 6063 (carburants) ; possible 619 si véhicule de société dédié aux déplacements — incertitude modérée.",
    },
    {
        "libelle": "VIREMENT N26 FREE PRO ABONNEMENT FIBRE",
        "compte_pcg": "625",
        "libelle_compte": "Frais de télécommunications",
        "confidence": 0.94,
        "explication": "Abonnement internet/télécom Free Pro -> 625.",
    },
    {
        "libelle": "PRELEVEMENT MAIF ASSURANCE PROFESSIONNELLE",
        "compte_pcg": "616",
        "libelle_compte": "Primes d'assurance",
        "confidence": 0.96,
        "explication": "Prime d'assurance professionnelle MAIF -> 616.",
    },
    {
        "libelle": "VIR SALAIRES NET MASSE PAIE 032026",
        "compte_pcg": "421",
        "libelle_compte": "Personnel - Rémunérations dues",
        "confidence": 0.97,
        "explication": "Paiement du net de la paie : débit du compte de tiers 421 (la charge 641 est constatée à la paie, pas au paiement).",
    },
    {
        "libelle": "CB UBER TRIP 4512 PARIS BUSINESS",
        "compte_pcg": "619",
        "libelle_compte": "Déplacements, missions et réceptions",
        "confidence": 0.93,
        "explication": "Course Uber business : transport du personnel -> 619 (ou 625 selon plan ; standard 619).",
    },
    {
        "libelle": "PAIEMENT CB CANVA PRO SUBSCRIPTION ANNUELLE",
        "compte_pcg": "651",
        "libelle_compte": "Redevances pour concessions, brevets, licences et droits similaires",
        "confidence": 0.90,
        "explication": "Abonnement SaaS/création graphique : redevance de licence logicielle -> 651 (alternative possible 618/6063 selon usage marketing).",
    },
    {
        "libelle": "COMMISSION BANQUE POPULAIRE TENUE DE COMPTE",
        "compte_pcg": "627",
        "libelle_compte": "Services bancaires et assimilés",
        "confidence": 0.97,
        "explication": "Frais de tenue de compte bancaire -> 627.",
    },
    {
        "libelle": "AGIOS INTERETS DEBITURS DECOUVERT",
        "compte_pcg": "661",
        "libelle_compte": "Charges d'intérêts",
        "confidence": 0.96,
        "explication": "Agios / intérêts débiteurs sur découvert -> 661.",
    },
    {
        "libelle": "VIR RECU CLIENT DUPONT FACTURE F2026-045",
        "compte_pcg": "706",
        "libelle_compte": "Prestations de services",
        "confidence": 0.91,
        "explication": "Encaissement client sur facture de prestation -> 706 (si marchandise vendue : 707).",
    },
    {
        "libelle": "CB LA POSTE COLISSIMO EXPEDITION",
        "compte_pcg": "626",
        "libelle_compte": "Frais postaux et de télécommunications",
        "confidence": 0.95,
        "explication": "Affranchissement/Colissimo : frais postaux -> 626.",
    },
    {
        "libelle": "PRELEVEMENT EXPERT-COMPTABLE CABINET MARTINEC",
        "compte_pcg": "622",
        "libelle_compte": "Rémunérations d'intermédiaires et honoraires",
        "confidence": 0.96,
        "explication": "Honoraires d'expert-comptable -> 622.",
    },
    {
        "libelle": "AMENDE PEA 440 ROUTIERE",
        "compte_pcg": "671",
        "libelle_compte": "Charges exceptionnelles sur opérations de gestion",
        "confidence": 0.94,
        "explication": "Amende routière (non déductible fiscalement mais passée en 671) -> charges exceptionnelles.",
    },
    # --- AJOUTS few-shot (cohérents avec KEYWORD_RULES du classifier) ---
    {
        "libelle": "CB REVOLUT FRAIS D'ABONNEMENT PREMIUM",
        "compte_pcg": "627",
        "libelle_compte": "Services bancaires et assimilés",
        "confidence": 0.95,
        "explication": "Abonnement/note Revolut : services bancaires -> 627 (jamais un achat).",
    },
    {
        "libelle": "PRLVT OPENAI API ABONNEMENT SAAS",
        "compte_pcg": "651",
        "libelle_compte": "Redevances pour concessions, brevets, licences",
        "confidence": 0.95,
        "explication": "Abonnement logiciel/SAAS/cloud (OpenAI, Google Cloud…) : redevance de licence -> 651.",
    },
    {
        "libelle": "VIREMENT RECU PRESTATION CLIENT MARTIN",
        "compte_pcg": "706",
        "libelle_compte": "Prestations de services",
        "confidence": 0.95,
        "explication": "Encaissement d'une prestation de services (flux entrant) -> produit 706.",
    },
    {
        "libelle": "FONDS AJOUTES COMPTE EXPLOITANT",
        "compte_pcg": "108",
        "libelle_compte": "Compte de l'exploitant",
        "confidence": 0.95,
        "explication": "Apport de l'exploitant sur compte courant (entreprise individuelle) -> capitaux propres 108, jamais une recette 7xx.",
    },
    {
        "libelle": "CARTE FNAC ACHAT MATERIEL INFORMATIQUE",
        "compte_pcg": "607",
        "libelle_compte": "Achats de marchandises / matériel",
        "confidence": 0.95,
        "explication": "Achat au débit chez Fnac/Darty/Boulanger : matériel informatique -> 607 (si > 500 € HT durable : 2183).",
    },
    {
        "libelle": "SELAS AVOCAT DURAND HONORAIRES PLAIDERIE",
        "compte_pcg": "622",
        "libelle_compte": "Rémunérations d'intermédiaires et honoraires",
        "confidence": 0.95,
        "explication": "Honoraires d'avocat / greffe / INPI -> 622.",
    },
]

# ---------------------------------------------------------------------------
# Prompt système
# ---------------------------------------------------------------------------
SYSTEM_PROMPT_CLASSIFY: str = f"""Tu es un expert-comptable français spécialisé dans la classification \
des écritures bancaires selon le Plan Comptable Général (PCG, règlement ANC 2014-03).

{PCG_REFERENCE}

TA MISSION : pour chaque libellé de transaction bancaire fourni, déterminer le compte PCG \
le plus probable (classe 1 à 7, numéro de 3 à 4 chiffres minimum, ex. "6061", "431", "512").

RÈGLES STRICTES :
- Réponds UNIQUEMENT avec un numéro de compte PCG de 3 à 6 chiffres choisi parmi le \
référentiel fourni, et une confiance entre 0 et 1.
- Réponds UNIQUEMENT avec un objet JSON valide, sans texte autour, sans balise markdown.
- Schéma : {{"compte_pcg": "<numéro>", "libelle_compte": "<intitulé PCG>", "confidence": <float 0..1>, "explication": "<1-2 phrases en français>"}}
- confidence = 1.0 si certitude totale (libellé explicite), baisse si ambiguïté (0.5 si très incertain).
- Ne jamais inventer un compte hors PCG. En cas de doute entre deux comptes, choisir le plus \
fréquent en pratique pour une PME de services/e-commerce française et réduire la confidence.
- Libellé vide, illisible ou sans lien identifiable avec l'activité -> renvoie \
{{"compte_pcg": "", "confidence": 0.0, "libelle_compte": "", "explication": "<pourquoi non classifiable>"}}.
- Sois concis : explication <= 200 caractères.

EXEMPLES (few-shot) :
{json.dumps(FEW_SHOT_EXAMPLES, ensure_ascii=False, indent=2)}
"""

# ---------------------------------------------------------------------------
# Prompt utilisateur (par transaction)
# ---------------------------------------------------------------------------
USER_PROMPT_TEMPLATE: str = """Classifie cette transaction bancaire française vers un compte PCG.

Libellé : "{libelle}"
Date : {date}
Montant : {montant} EUR ({sens})

Réponds uniquement en JSON conforme au schéma demandé."""


def build_user_prompt(libelle: str, date: str = "", montant: float = 0.0) -> str:
    """Construit le prompt utilisateur pour une transaction."""
    sens = "débit / dépense" if montant <= 0 else "crédit / recette"
    return USER_PROMPT_TEMPLATE.format(
        libelle=libelle.replace('"', "'").strip() or "(libellé vide)",
        date=date or "(inconnue)",
        montant=f"{montant:.2f}".replace(".", ","),
        sens=sens,
    )


# ---------------------------------------------------------------------------
# Prompt de validation (batch léger pour auto-vérification éventuelle)
# ---------------------------------------------------------------------------
SELF_CHECK_PROMPT: str = """Vérifie si ce compte PCG est cohérent pour le libellé donné.
Libellé : "{libelle}"
Compte proposé : {compte_pcg} ({libelle_compte})
Explication : {explication}

Réponds en JSON uniquement : {{"valide": true/false, "compte_corrige": "<ou ''>", "confidence_ajustee": <float>}}"""
