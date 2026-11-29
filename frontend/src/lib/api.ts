import type {
  BalanceResponse,
  ClassifyResponse,
  CompanyInfo,
  CompanyResponse,
  RawTransaction,
  UploadCSVResponse,
  ValidateResponse,
} from "@/types";

/**
 * Client HTTP vers l'API FastAPI AICCOUNTING.
 * URL de base via NEXT_PUBLIC_API_URL (défaut : http://localhost:8000).
 */
const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

// Token Bearer optionnel (vide = auth désactivée côté backend en dev local).
const API_TOKEN = process.env.NEXT_PUBLIC_API_TOKEN ?? "";

export class ApiError extends Error {
  status: number;
  detail?: string;

  constructor(status: number, message: string, detail?: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
}

async function parseError(res: Response): Promise<never> {
  let detail: string | undefined;
  try {
    const body = await res.json();
    detail = typeof body?.detail === "string" ? body.detail : JSON.stringify(body?.detail ?? body);
  } catch {
    detail = await res.text().catch(() => undefined);
  }
  console.error(`[api] ${res.status} ${res.url} — ${detail ?? res.statusText}`);
  throw new ApiError(res.status, `Erreur API (${res.status})`, detail);
}

async function request<T>(path: string, init?: RequestInit, timeoutMs = 120_000): Promise<T> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(`${API_URL}${path}`, {
      ...init,
      signal: controller.signal,
      headers: {
        Accept: "application/json",
        ...(API_TOKEN ? { Authorization: `Bearer ${API_TOKEN}` } : {}),
        ...(init?.headers ?? {}),
      },
    });
    if (!res.ok) await parseError(res);
    return (await res.json()) as T;
  } catch (err) {
    if (err instanceof ApiError) throw err;
    if ((err as Error)?.name === "AbortError") {
      throw new ApiError(408, "Délai dépassé", `L'API n'a pas répondu dans les ${timeoutMs / 1000}s.`);
    }
    throw new ApiError(0, "API injoignable", `Vérifiez que le backend tourne sur ${API_URL}.`);
  } finally {
    clearTimeout(timer);
  }
}

/** Upload d'un CSV bancaire avec suivi de progression (XHR pour progress events). */
export function uploadCsv(
  file: File,
  onProgress?: (percent: number) => void
): Promise<UploadCSVResponse> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    const form = new FormData();
    form.append("file", file);

    xhr.open("POST", `${API_URL}/api/v1/upload-csv`);
    xhr.responseType = "json";

    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) onProgress?.(Math.round((e.loaded / e.total) * 100));
    };

    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        onProgress?.(100);
        resolve(xhr.response as UploadCSVResponse);
      } else {
        const detail =
          typeof xhr.response?.detail === "string"
            ? xhr.response.detail
            : xhr.responseText || xhr.statusText;
        console.error(`[uploadCsv] ${xhr.status} — ${detail}`);
        reject(new ApiError(xhr.status, "Échec de l'upload", String(detail)));
      }
    };

    xhr.onerror = () => reject(new ApiError(0, "Réseau", `Impossible de joindre ${API_URL}.`));
    xhr.ontimeout = () => reject(new ApiError(408, "Délai dépassé", "Upload trop long."));
    xhr.timeout = 120_000;
    xhr.send(form);
  });
}

/** Classification PCG des transactions via Ollama. */
export function classifyTransactions(transactions: RawTransaction[]): Promise<ClassifyResponse> {
  return request<ClassifyResponse>("/api/v1/classify", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ transactions }),
  });
}

/** État de progression renvoyé par GET /api/v1/classify/progress. */
export interface ClassifyProgress {
  running: boolean;
  total: number;
  done: number;
  percent: number;
}

/**
 * Progression RÉELLE de la classification en cours (polling frontend, toutes
 * les ~800 ms entre l'appel POST /classify et sa réponse).
 * Lève un ApiError si l'endpoint est indisponible (ex. 404 : backend ancien) —
 * l'appelant doit alors replier sur une animation indéterminée.
 */
export function getClassifyProgress(): Promise<ClassifyProgress> {
  // Timeout court : le polling ne doit jamais bloquer l'UI.
  return request<ClassifyProgress>("/api/v1/classify/progress", { method: "GET" }, 5_000);
}

/** Validation manuelle -> génération des écritures en partie double en base. */
export function validateTransactions(
  transactions: Array<{
    id: number;
    date: string;
    libelle: string;
    debit: number;
    credit: number;
    compte_pcg: string;
    contrepartie_pcg?: string;
    tva_rate?: number | null;
  }>
): Promise<ValidateResponse> {
  return request<ValidateResponse>("/api/v1/transactions/validate", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ transactions }),
  });
}

/** Balance générale des écritures enregistrées (contrat complet : is_balanced, empty…). */
export function getBalance(): Promise<BalanceResponse> {
  return request<BalanceResponse>("/api/v1/balance");
}

/**
 * Téléchargement d'un document INPI via le fetch centralisé
 * (header Authorization conditionnel inclus).
 * @param slug balance-sheet | income-statement | pv-ag | confidentiality
 * @param format "html" (défaut) ou "pdf"
 */
export async function fetchDocument(
  slug: string,
  format: "html" | "pdf" = "html"
): Promise<Response> {
  const query = format === "pdf" ? "?format=pdf" : "";
  return requestRaw(`/api/v1/documents/${slug}${query}`);
}

/** Requête brute (réponse non-JSON conservée : HTML, PDF, blob…). */
async function requestRaw(path: string, timeoutMs = 120_000): Promise<Response> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(`${API_URL}${path}`, {
      signal: controller.signal,
      headers: {
        ...(API_TOKEN ? { Authorization: `Bearer ${API_TOKEN}` } : {}),
      },
    });
    if (!res.ok) await parseError(res);
    return res;
  } catch (err) {
    if (err instanceof ApiError) throw err;
    if ((err as Error)?.name === "AbortError") {
      throw new ApiError(408, "Délai dépassé", `L'API n'a pas répondu dans les ${timeoutMs / 1000}s.`);
    }
    throw new ApiError(0, "API injoignable", `Vérifiez que le backend tourne sur ${API_URL}.`);
  } finally {
    clearTimeout(timer);
  }
}

/** Récupère un document INPI en texte HTML (pour prévisualisation inline). */
export async function getDocumentHtml(slug: string): Promise<string> {
  const res = await fetchDocument(slug, "html");
  return await res.text();
}

/**
 * Récupère un document INPI en blob. Retourne aussi le content-type afin que
 * l'appelant détecte le fallback HTML (GTK3/WeasyPrint absents) quand il
 * demandait un PDF.
 */
export async function getDocumentBlob(
  slug: string,
  format: "html" | "pdf" = "pdf"
): Promise<{ blob: Blob; contentType: string }> {
  const res = await fetchDocument(slug, format);
  return { blob: await res.blob(), contentType: res.headers.get("content-type") ?? "" };
}

/** Téléchargement du FEC (Fichier des Écritures Comptables). */
export async function downloadFec(): Promise<Blob> {
  const res = await fetchDocumentLegacyFec();
  return res.blob();
}

async function fetchDocumentLegacyFec(): Promise<Response> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 60_000);
  try {
    const res = await fetch(`${API_URL}/api/v1/export/fec`, { signal: controller.signal });
    if (!res.ok) await parseError(res);
    return res;
  } finally {
    clearTimeout(timer);
  }
}

/**
 * Déclenche le téléchargement d'un blob côté client.
 * revokeObjectURL différé : certains navigateurs annulent le téléchargement
 * si l'URL est révoquée immédiatement après click().
 */
export function downloadBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export { API_URL };

// ---------------------------------------------------------------------------
// Branding « page patron » — informations société + logo
// ---------------------------------------------------------------------------

/** Récupère les infos société courantes (pré-remplissage du formulaire). */
export function getCompany(): Promise<CompanyResponse> {
  return request<CompanyResponse>("/api/v1/documents/company", { method: "GET" }, 15_000);
}

/**
 * Enregistre les infos société (+ logo data URI ≤ 1 Mo).
 * Le backend rejette un logo > 1 Mo en 422 — l'appelant doit afficher le detail.
 */
export function setCompany(info: CompanyInfo): Promise<{ status: string; company: CompanyInfo }> {
  return request<{ status: string; company: CompanyInfo }>("/api/v1/documents/company", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(info),
  });
}
