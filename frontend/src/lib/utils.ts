import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";

/** Fusionne des classes Tailwind en résolvant les conflits (helper shadcn/ui). */
export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

/** Formate un montant en EUR (fr-FR) : 1 234,56 €. */
export function formatAmount(value: number): string {
  return new Intl.NumberFormat("fr-FR", {
    style: "currency",
    currency: "EUR",
  }).format(value);
}

/** Formate une date ISO (YYYY-MM-DD) en fr-FR. */
export function formatDate(iso: string): string {
  const d = new Date(`${iso}T00:00:00`);
  if (Number.isNaN(d.getTime())) return iso;
  return new Intl.DateTimeFormat("fr-FR", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
  }).format(d);
}

/** Couleur associée à un score de confiance (vert ≥ 0.90, orange 0.70–0.89, rouge < 0.70). */
export function confidenceColor(confidence: number): string {
  if (confidence >= 0.9) return "text-emerald-500";
  if (confidence >= 0.7) return "text-amber-500";
  return "text-red-500";
}
