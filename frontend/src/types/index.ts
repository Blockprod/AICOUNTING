/**
 * AICCOUNTING — Types partagés front/back (miroir des schémas Pydantic du backend).
 */

/** Transaction normalisée renvoyée par POST /api/v1/upload-csv */
export interface RawTransaction {
  id: number;
  date: string; // ISO YYYY-MM-DD
  libelle: string;
  debit: number;
  credit: number;
  montant: number; // credit - debit (signe bancaire)
}

/** Réponse de POST /api/v1/upload-csv */
export interface UploadCSVResponse {
  status: string;
  filename: string;
  nb_transactions: number;
  total_debit: number;
  total_credit: number;
  solde: number;
  transactions: RawTransaction[];
}

/** Statuts de validation d'une ligne */
export type ValidationStatus = "pending" | "auto_validated" | "needs_review" | "validated";

/** Transaction enrichie par la classification PCG */
export interface ClassifiedTransaction extends RawTransaction {
  compte_pcg: string;
  libelle_compte?: string;
  confidence: number; // 0..1
  explication?: string;
  modele_utilise?: string;
  statut: ValidationStatus;
}

/** Éléments de réponse de POST /api/v1/classify */
export interface ClassifySummary {
  total: number;
  auto_validated: number;
  needs_review: number;
}

export interface ClassifyResponse {
  status: string;
  summary: ClassifySummary;
  results: ClassifiedTransaction[];
}

/** Ligne de la balance générale — GET /api/v1/balance */
export interface BalanceRow {
  compte_num: string;
  compte_lib: string;
  total_debit: number;
  total_credit: number;
  solde_debiteur: number;
  solde_crediteur: number;
}

export interface BalanceResponse {
  status: string;
  nb_ecritures: number;
  total_debit: number;
  total_credit: number;
  equilibre: boolean;
  rows: BalanceRow[];
}

/** Payload de POST /api/v1/transactions/validate */
export interface ValidateRequest {
  transactions: Array<{
    id: number;
    date: string;
    libelle: string;
    debit: number;
    credit: number;
    compte_pcg: string;
    contrepartie_pcg?: string;
    tva_rate?: number | null;
  }>;
}

export interface ValidationErrorItem {
  id: number;
  erreur: string;
}

export interface ValidateResponse {
  status: string;
  nb_validees: number;
  nb_rejetees: number;
  ecritures: Array<Record<string, unknown>>;
  erreurs: ValidationErrorItem[];
}

/** Compte PCG pour l'autocomplétion */
export interface PcgAccount {
  numero: string;
  libelle: string;
}
