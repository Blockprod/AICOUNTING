"use client";

import { motion } from "framer-motion";
import { CheckCheck, FileWarning, Info, ShieldCheck } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { pcgLabel } from "@/lib/pcg";
import { cn, confidenceColor, formatAmount, formatDate } from "@/lib/utils";
import type { ClassifiedTransaction } from "@/types";

export interface ValidationTableProps {
  transactions: ClassifiedTransaction[];
  /** true pendant la classification / l'auto-validation en cours. */
  busy?: boolean;
}

/** Code couleur selon le score de confiance : vert ≥0.90, orange 0.70–0.89, rouge <0.70. */
function confidenceBadge(confidence: number) {
  if (confidence >= 0.9) return <Badge variant="success">{Math.round(confidence * 100)}%</Badge>;
  if (confidence >= 0.7) return <Badge variant="warning">{Math.round(confidence * 100)}%</Badge>;
  return <Badge variant="destructive">{Math.round(confidence * 100)}%</Badge>;
}

/**
 * Badge de statut — PUREMENT INFORMATIONNEL :
 * - « Auto-validée » (vert) dès que la ligne est validée ou auto_validée ;
 * - « Auto-validée — confiance faible » (orange) si needs_review :
 *   la ligne reste auto-validée, le badge signale seulement une confiance
 *   faible (transparence pour le utilisateur non comptable).
 */
function StatusBadge({ statut }: { statut: ClassifiedTransaction["statut"] }) {
  switch (statut) {
    case "validated":
      return (
        <Badge variant="success" className="gap-1">
          <ShieldCheck className="h-3 w-3" /> Auto-validée
        </Badge>
      );
    case "auto_validated":
      return (
        <Badge variant="success" className="gap-1">
          <CheckCheck className="h-3 w-3" /> Auto-validée
        </Badge>
      );
    case "needs_review":
      return (
        <Badge variant="warning" className="gap-1" title="Ligne quand même auto-validée ; confiance faible affichée pour transparence.">
          <Info className="h-3 w-3" /> Auto-validée — confiance faible
        </Badge>
      );
    default:
      return (
        <Badge variant="outline" className="gap-1">
          <CheckCheck className="h-3 w-3 text-emerald-500" /> Auto-validée
        </Badge>
      );
  }
}

/**
 * Récapitulatif LECTURE SEULE des imputations auto-validées :
 * - aucune édition inline du compte, aucune case à cocher, aucun bouton de
 *   validation (la validation est 100 % automatique côté page) ;
 * - colonnes : Date, Libellé, Débit, Crédit, Compte PCG (+ libellé),
 *   Confiance, Statut.
 */
export function ValidationTable({ transactions, busy }: ValidationTableProps) {
  const lowConfidenceCount = transactions.filter((t) => t.statut === "needs_review").length;

  if (transactions.length === 0) {
    return (
      <div className="flex min-h-[200px] flex-col items-center justify-center gap-2 rounded-lg border border-dashed text-sm text-muted-foreground">
        <FileWarning className="h-6 w-6" />
        {busy ? "Classification puis auto-validation en cours…" : "Aucune transaction importée pour le moment."}
      </div>
    );
  }

  return (
    <div className="space-y-3">
      {/* En-tête informatif (lecture seule) */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-xs font-medium text-muted-foreground">
          Récapitulatif des imputations auto-validées
        </p>
        <p className="text-xs text-muted-foreground">
          {transactions.length} ligne(s) — toutes auto-validées automatiquement
          {lowConfidenceCount > 0 &&
            ` · ${lowConfidenceCount} avec confiance faible (informationnel)`}
        </p>
      </div>

      <div className="overflow-x-auto rounded-lg border bg-card">
        <Table className="min-w-[820px]">
          <TableHeader>
            <TableRow className="hover:bg-transparent">
              <TableHead className="w-28">Date</TableHead>
              <TableHead>Libellé</TableHead>
              <TableHead className="text-right">Débit</TableHead>
              <TableHead className="text-right">Crédit</TableHead>
              <TableHead className="w-52">Compte PCG</TableHead>
              <TableHead className="w-24 text-center">Confiance</TableHead>
              <TableHead className="w-44 text-center">Statut</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {transactions.map((tx, i) => (
              <motion.tr
                key={tx.id}
                initial={{ opacity: 0 }}
                animate={{ opacity: 1 }}
                transition={{ delay: Math.min(i * 0.012, 0.3) }}
                className={cn(
                  "border-b last:border-0",
                  tx.statut === "needs_review" && "bg-amber-500/[0.04]"
                )}
              >
                <TableCell className="tabular whitespace-nowrap text-muted-foreground">
                  {formatDate(tx.date)}
                </TableCell>
                <TableCell className="max-w-[320px]">
                  <p className="truncate font-medium" title={tx.libelle}>
                    {tx.libelle || <span className="italic text-muted-foreground">(vide)</span>}
                  </p>
                  {tx.explication && (
                    <p className="truncate text-xs text-muted-foreground" title={tx.explication}>
                      {tx.explication}
                    </p>
                  )}
                </TableCell>
                <TableCell className="tabular text-right text-red-400">
                  {tx.debit > 0 ? formatAmount(tx.debit) : "—"}
                </TableCell>
                <TableCell className="tabular text-right text-emerald-400">
                  {tx.credit > 0 ? formatAmount(tx.credit) : "—"}
                </TableCell>
                <TableCell>
                  <span className="tabular inline-flex items-baseline gap-1 text-sm font-semibold">
                    {tx.compte_pcg || "—"}
                    {pcgLabel(tx.compte_pcg) && (
                      <span className="hidden truncate text-xs font-normal text-muted-foreground lg:inline">
                        · {pcgLabel(tx.compte_pcg)}
                      </span>
                    )}
                  </span>
                </TableCell>
                <TableCell className={cn("tabular text-center", confidenceColor(tx.confidence))}>
                  {confidenceBadge(tx.confidence)}
                </TableCell>
                <TableCell className="text-center">
                  <StatusBadge statut={tx.statut} />
                </TableCell>
              </motion.tr>
            ))}
          </TableBody>
        </Table>
      </div>
    </div>
  );
}
