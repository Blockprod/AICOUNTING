import type { PcgAccount } from "@/types";

/**
 * Extrait du Plan Comptable Général (PCG — règlement ANC 2014-03) le plus
 * courant pour la saisie d'un relevé bancaire de PME française.
 * Sert à l'autocomplétion / validation inline du compte dans ValidationTable.
 */
export const PCG_ACCOUNTS: PcgAccount[] = [
  // --- Classe 2 : immobilisations -------------------------------------
  { numero: "205", libelle: "Concessions, brevets, licences, logiciels" },
  { numero: "213", libelle: "Constructions" },
  { numero: "215", libelle: "Installations techniques, matériel et outillage" },
  { numero: "2183", libelle: "Matériel de bureau et informatique" },
  { numero: "2184", libelle: "Mobilier" },
  { numero: "2805", libelle: "Amortissements des logiciels" },
  // --- Classe 4 : tiers -------------------------------------------------
  { numero: "401", libelle: "Fournisseurs" },
  { numero: "4091", libelle: "Fournisseurs — avances et acomptes versés" },
  { numero: "411", libelle: "Clients" },
  { numero: "4116", libelle: "Clients — factures à établir" },
  { numero: "4191", libelle: "Clients — avances et acomptes reçus" },
  { numero: "421", libelle: "Personnel — rémunérations dues" },
  { numero: "431", libelle: "Sécurité sociale (URSSAF)" },
  { numero: "437", libelle: "Autres organismes sociaux" },
  { numero: "44551", libelle: "TVA à décaisser" },
  { numero: "44566", libelle: "TVA déductible sur autres biens et services" },
  { numero: "44567", libelle: "Crédit de TVA à reporter" },
  { numero: "44571", libelle: "TVA collectée" },
  { numero: "447", libelle: "Organismes publics (amendes, taxes)" },
  { numero: "455", libelle: "Associés — comptes courants" },
  { numero: "467", libelle: "Autres comptes de tiers" },
  // --- Classe 5 : trésorerie --------------------------------------------
  { numero: "512", libelle: "Banque" },
  { numero: "530", libelle: "Caisse" },
  { numero: "581", libelle: "Virements internes" },
  // --- Classe 6 : charges -----------------------------------------------
  { numero: "601", libelle: "Achats stockés de matières premières" },
  { numero: "6037", libelle: "Variation des stocks de marchandises" },
  { numero: "604", libelle: "Achats d'études et prestations de services" },
  { numero: "6061", libelle: "Fournitures non stockables — électricité" },
  { numero: "6063", libelle: "Fournitures d'entretien et petit équipement" },
  { numero: "6064", libelle: "Fournitures administratives" },
  { numero: "607", libelle: "Achats de marchandises" },
  { numero: "611", libelle: "Sous-traitance générale" },
  { numero: "613", libelle: "Locations" },
  { numero: "6132", libelle: "Locations immobilières" },
  { numero: "615", libelle: "Entretien et réparations" },
  { numero: "616", libelle: "Primes d'assurance" },
  { numero: "619", libelle: "Déplacements, missions et réceptions" },
  { numero: "622", libelle: "Honoraires" },
  { numero: "6226", libelle: "Honoraires commissions" },
  { numero: "623", libelle: "Publications, documentation" },
  { numero: "625", libelle: "Frais de télécommunications" },
  { numero: "6255", libelle: "Déplacements, missions, réceptions" },
  { numero: "626", libelle: "Frais postaux et télécommunications" },
  { numero: "627", libelle: "Services bancaires et assimilés" },
  { numero: "6281", libelle: "Documentation" },
  { numero: "635", libelle: "Impôts, taxes et versements assimilés" },
  { numero: "641", libelle: "Salaires, appointements" },
  { numero: "645", libelle: "Charges de sécurité sociale et de prévoyance" },
  { numero: "651", libelle: "Redevances contrats de location (crédit-bail)" },
  { numero: "655", libelle: "Produits de services cédés et charges afférentes" },
  { numero: "656", libelle: "Pertes sur créances irrécouvrables" },
  { numero: "661", libelle: "Charges d'intérêts" },
  { numero: "667", libelle: "Charges assimilées — pertes de change" },
  { numero: "671", libelle: "Charges exceptionnelles sur opérations de gestion" },
  { numero: "6811", libelle: "Dotations aux amortissements des immobilisations incorporelles" },
  { numero: "6815", libelle: "Dotations aux amortissements des immobilisations corporelles" },
  // --- Classe 7 : produits ------------------------------------------------
  { numero: "701", libelle: "Ventes de produits finis" },
  { numero: "706", libelle: "Prestations de services" },
  { numero: "707", libelle: "Ventes de marchandises" },
  { numero: "758", libelle: "Produits divers de gestion courante" },
  { numero: "762", libelle: "Intérêts des comptes courants et dépôts" },
  { numero: "768", libelle: "Autres produits financiers" },
  { numero: "771", libelle: "Produits exceptionnels sur opérations de gestion" },
];

/** Map numéro -> libellé pour résolution rapide. */
export const PCG_MAP: ReadonlyMap<string, string> = new Map(
  PCG_ACCOUNTS.map((a) => [a.numero, a.libelle])
);

/** Un numéro est valide s'il correspond à un compte connu ou au moins 3 chiffres. */
export function isValidPcgAccount(numero: string): boolean {
  const clean = numero.trim();
  if (PCG_MAP.has(clean)) return true;
  return /^\d{3,6}$/.test(clean);
}

/** Libellé connu pour un numéro (sinon chaîne vide). */
export function pcgLabel(numero: string): string {
  return PCG_MAP.get(numero.trim()) ?? "";
}
