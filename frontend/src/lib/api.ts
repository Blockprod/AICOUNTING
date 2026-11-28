import type {
  BalanceResponse,
  ClassifyResponse,
  RawTransaction,
  UploadCSVResponse,
  ValidateResponse,
} from "@/types";

/**
 * Client HTTP vers l'API FastAPI AICCOUNTING.
 * URL de base via NEXT_PUBLIC_API_URL (défaut : http://localhost:8000).
 */
const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

// Token Bearer optionnel (doit correspondre à AICOUNTING_API_TOKEN du backend).
// Vide => header Authorization non envoyé (auth désactivée côté backend).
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

/** Balance générale des écritures enregistrées. */
export function getBalance(): Promise<BalanceResponse> {
  return request<BalanceResponse>("/api/v1/balance");
}

/** Téléchargement du FEC (Fichier des Écritures Comptables). */
export async function downloadFec(): Promise<Blob> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 60_000);
  try {
    const res = await fetch(`${API_URL}/api/v1/export/fec`, { signal: controller.signal });
    if (!res.ok) await parseError(res);
    return await res.blob();
  } finally {
    clearTimeout(timer);
  }
}

export { API_URL };
