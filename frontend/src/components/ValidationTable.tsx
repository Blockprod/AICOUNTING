"use client";

import { useMemo, useState } from "react";
import { motion } from "framer-motion";
import { CheckCheck, FileWarning, PencilLine, ShieldCheck } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { PCG_ACCOUNTS, isValidPcgAccount, pcgLabel } from "@/lib/pcg";
import { cn, confidenceColor, formatAmount, formatDate } from "@/lib/utils";
import type { ClassifiedTransaction } from "@/types";

export interface ValidationTableProps {
  transactions: ClassifiedTransaction[];
  /** Édition inline du compte PCG proposé. */
  onEditAccount: (id: number, compte: string) => void;
  /** Valider les lignes sélectionnées. */
  onValidateSelection: (ids: number[]) => void;
  /** Valider toutes les lignes (sauf celles sans compte valide). */
  onValidateAll: () => void;
  busy?: boolean;
}

/** Code couleur selon le score de confiance : vert ≥0.90, orange 0.70–0.89, rouge <0.70. */
function confidenceBadge(confidence: number) {
  if (confidence >= 0.9) return <Badge variant="success">{Math.round(confidence * 100)}%</Badge>;
  if (confidence >= 0.7) return <Badge variant="warning">{Math.round(confidence * 100)}%</Badge>;
  return <Badge variant="destructive">{Math.round(confidence * 100)}%</Badge>;
}

function StatusBadge({ statut }: { statut: ClassifiedTransaction["statut"] }) {
  switch (statut) {
    case "validated":
      return (
        <Badge variant="success" className="gap-1">
          <ShieldCheck className="h-3 w-3" /> Validée
        </Badge>
      );
    case "auto_validated":
      return (
        <Badge variant="secondary" className="gap-1">
          <CheckCheck className="h-3 w-3 text-emerald-500" /> Auto
        </Badge>
      );
    case "needs_review":
      return (
        <Badge variant="warning" className="gap-1">
          <PencilLine className="h-3 w-3" /> À revoir
        </Badge>
      );
    default:
      return <Badge variant="outline">En attente</Badge>;
  }
}

/**
 * Tableau de validation des imputations comptables :
 * - colonnes Date, Libellé, Débit, Crédit, Compte PCG, Confiance, Statut
 * - édition inline du compte pour les lignes à reviewer
 * - sélection multiple + boutons « Valider la sélection » / « Valider tout »
 */
export function ValidationTable({
  transactions,
  onEditAccount,
  onValidateSelection,
  onValidateAll,
  busy,
}: ValidationTableProps) {
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [editingId, setEditingId] = useState<number | null>(null);
  const [draft, setDraft] = useState("");

  const reviewableIds = useMemo(
    () => transactions.filter((t) => t.statut === "needs_review").map((t) => t.id),
    [transactions]
  );

  const allSelected = selected.size > 0 && selected.size === transactions.length;

  const toggleRow = (id: number) =>
    setSelected((prev) => {
      const next = new Set(prev);
      next.has(id) ? next.delete(id) : next.add(id);
      return next;
    });

  const toggleAll = () =>
    setSelected(allSelected ? new Set() : new Set(transactions.map((t) => t.id)));

  const startEdit = (tx: ClassifiedTransaction) => {
    setEditingId(tx.id);
    setDraft(tx.compte_pcg ?? "");
  };

  const commitEdit = (id: number) => {
    const value = draft.trim();
    if (!value || isValidPcgAccount(value)) {
      onEditAccount(id, value);
      setEditingId(null);
    }
  };

  if (transactions.length === 0) {
    return (
      <div className="flex min-h-[200px] flex-col items-center justify-center gap-2 rounded-lg border border-dashed text-sm text-muted-foreground">
        <FileWarning className="h-6 w-6" />
        Aucune transaction importée pour le moment.
      </div>
    );
  }

  return (
    <div className="space-y-3">
      {/* Barre d'actions */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-xs text-muted-foreground">
          {transactions.length} ligne(s) — {reviewableIds.length} à revoir
          {selected.size > 0 && ` — ${selected.size} sélectionnée(s)`}
        </p>
        <div className="flex flex-wrap gap-2">
          <Button
            size="sm"
            variant="outline"
            disabled={busy || selected.size === 0}
            onClick={() => onValidateSelection([...selected])}
          >
            <CheckCheck /> Valider la sélection ({selected.size})
          </Button>
          <Button size="sm" disabled={busy} onClick={onValidateAll}>
            <ShieldCheck /> Valider tout
          </Button>
        </div>
      </div>

      <div className="overflow-x-auto rounded-lg border bg-card">
        <Table className="min-w-[860px]">
          <TableHeader>
            <TableRow className="hover:bg-transparent">
              <TableHead className="w-10">
                <input
                  type="checkbox"
                  aria-label="Tout sélectionner"
                  checked={allSelected}
                  onChange={toggleAll}
                  className="h-4 w-4 cursor-pointer accent-[hsl(var(--primary))]"
                />
              </TableHead>
              <TableHead className="w-28">Date</TableHead>
              <TableHead>Libellé</TableHead>
              <TableHead className="text-right">Débit</TableHead>
              <TableHead className="text-right">Crédit</TableHead>
              <TableHead className="w-40">Compte PCG proposé</TableHead>
              <TableHead className="w-24 text-center">Confiance</TableHead>
              <TableHead className="w-28 text-center">Statut</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {transactions.map((tx, i) => {
              const editable = tx.statut !== "validated";
              const accountValid = !tx.compte_pcg || isValidPcgAccount(tx.compte_pcg);
              return (
                <motion.tr
                  key={tx.id}
                  initial={{ opacity: 0 }}
                  animate={{ opacity: 1 }}
                  transition={{ delay: Math.min(i * 0.012, 0.3) }}
                  className={cn(
                    "border-b last:border-0",
                    tx.statut === "needs_review" && "bg-amber-500/[0.04]",
                    tx.statut === "validated" && "opacity-70"
                  )}
                >
                  <TableCell>
                    <input
                      type="checkbox"
                      aria-label={`Sélectionner la ligne ${tx.id}`}
                      checked={selected.has(tx.id)}
                      onChange={() => toggleRow(tx.id)}
                      disabled={!editable}
                      className="h-4 w-4 cursor-pointer accent-[hsl(var(--primary))] disabled:cursor-not-allowed"
                    />
                  </TableCell>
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
                    {editingId === tx.id ? (
                      <input
                        autoFocus
                        value={draft}
                        list="pcg-accounts"
                        onChange={(e) => setDraft(e.target.value)}
                        onBlur={() => commitEdit(tx.id)}
                        onKeyDown={(e) => {
                          if (e.key === "Enter") commitEdit(tx.id);
                          if (e.key === "Escape") setEditingId(null);
                        }}
                        placeholder="ex : 607"
                        aria-label="Compte PCG"
                        className={cn(
                          "tabular h-8 w-24 rounded-md border bg-background px-2 text-sm outline-none focus:ring-2 focus:ring-ring",
                          !isValidPcgAccount(draft) && draft !== "" && "border-red-500"
                        )}
                      />
                    ) : (
                      <button
                        type="button"
                        disabled={!editable || busy}
                        onClick={() => startEdit(tx)}
                        title={editable ? "Cliquer pour modifier le compte" : undefined}
                        className={cn(
                          "tabular inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-sm font-semibold",
                          accountValid ? "text-foreground" : "text-red-500",
                          editable && !busy && "hover:bg-accent hover:text-accent-foreground"
                        )}
                      >
                        {tx.compte_pcg || "—"}
                        {pcgLabel(tx.compte_pcg) && (
                          <span className="hidden truncate text-xs font-normal text-muted-foreground lg:inline">
                            · {pcgLabel(tx.compte_pcg)}
                          </span>
                        )}
                      </button>
                    )}
                  </TableCell>
                  <TableCell className={cn("tabular text-center", confidenceColor(tx.confidence))}>
                    {confidenceBadge(tx.confidence)}
                  </TableCell>
                  <TableCell className="text-center">
                    <StatusBadge statut={tx.statut} />
                  </TableCell>
                </motion.tr>
              );
            })}
          </TableBody>
        </Table>
        {/* Suggestions PCG pour l'édition inline (autocomplétion native) */}
        <datalist id="pcg-accounts">
          {PCG_ACCOUNTS.map((a) => (
            <option key={a.numero} value={a.numero}>
              {a.libelle}
            </option>
          ))}
        </datalist>
      </div>
    </div>
  );
}
