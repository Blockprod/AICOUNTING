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
  /** Anomalies non bloquantes (lignes ignorées, montants illisibles ou ambigus). */
  warnings: string[];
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

/** Ligne de la balance générale — GET /api/v1/balance (miroir du bloc `balance` backend) */
export interface BalanceRow {
  compte: string;
  libelle: string;
  debit_total: string;
  credit_total: string;
  debit_solde: string;
  credit_solde: string;
}

/** Bloc `balance` renvoyé par GET /api/v1/balance (toutes valeurs Decimal -> chaînes). */
export interface BalanceBlock {
  rows: BalanceRow[];
  total_debit: string;
  total_credit: string;
  total_debit_solde: string;
  total_credit_solde: string;
  balanced: boolean;
}

/** Contrat complet de GET /api/v1/balance. */
export interface BalanceResponse {
  status: string;
  balance: BalanceBlock;
  par_classe: Record<string, string>;
  nb_ecritures: number;
  total_debit: string;
  total_credit: string;
  is_balanced: boolean;
  empty: boolean;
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

/** Transaction non comptabilisée par POST /api/v1/transactions/validate. */
export interface ValidationErrorItem {
  id: number;
  raison: string;
}

/**
 * Réponse de POST /api/v1/transactions/validate — miroir EXACT de
 * backend/app/main.py::validate_transactions (contrat vérifié par
 * backend/tests/test_api_contract.py).
 */
export interface ValidateResponse {
  status: "success" | "partial" | "warning";
  entries_created: number;
  compte_corrected: number;
  rejected: number;
  errors: ValidationErrorItem[];
  invalid_accounts: number;
  skipped: number;
  netted: number;
  journal_balanced: boolean;
  total_entries_in_journal: number;
  /** "memory_only" : écritures NON enregistrées en base (perdues au redémarrage). */
  persistence: "persisted" | "memory_only";
  warning?: string;
}

/** Compte PCG pour l'autocomplétion */
export interface PcgAccount {
  numero: string;
  libelle: string;
}

/**
 * Informations société (« page patron » des documents INPI brandés).
 * Miroir frontend du modèle Pydantic CompanyInfo (backend/app/main.py).
 */
export interface CompanyInfo {
  name: string;
  legal_form: string;
  capital: string;
  address: string;
  city: string;
  rcs: string;
  siret: string;
  vat_number: string;
  manager: string;
  /** Logo en data URI base64 (ex. "data:image/png;base64,iVBOR…") — max 1 Mo. */
  logo_data_uri: string;
}

/** Réponse GET/POST /api/v1/documents/company. */
export interface CompanyResponse {
  status: string;
  company: CompanyInfo;
}
