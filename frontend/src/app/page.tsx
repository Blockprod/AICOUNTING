"use client";

import { useCallback, useMemo, useState } from "react";
import { motion } from "framer-motion";
import {
  AlertTriangle,
  CheckCircle2,
  Download,
  FileSpreadsheet,
  Loader2,
  Sparkles,
  Wallet,
} from "lucide-react";

import { DropZone } from "@/components/DropZone";
import { ValidationTable } from "@/components/ValidationTable";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { AppToastProvider, useAppToast } from "@/components/ui/toaster";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { classifyTransactions, downloadFec, getBalance, validateTransactions, ApiError } from "@/lib/api";
import { cn, formatAmount } from "@/lib/utils";
import type { BalanceRow, ClassifiedTransaction, RawTransaction } from "@/types";

/* ------------------------------------------------------------------ */
/* Stepper 3 étapes : Upload -> Validation -> Export                   */
/* ------------------------------------------------------------------ */
const STEPS = [
  { key: 1, label: "Upload", icon: FileSpreadsheet },
  { key: 2, label: "Validation", icon: Sparkles },
  { key: 3, label: "Export", icon: Download },
] as const;

function Stepper({ current }: { current: 1 | 2 | 3 }) {
  return (
    <ol className="flex items-center gap-2 sm:gap-4">
      {STEPS.map((step, i) => {
        const done = current > step.key;
        const active = current === step.key;
        const Icon = step.icon;
        return (
          <li key={step.key} className="flex items-center gap-2 sm:gap-4">
            <motion.div
              animate={{ scale: active ? 1.05 : 1 }}
              className={cn(
                "flex items-center gap-2 rounded-full border px-3 py-1.5 text-xs font-medium transition-colors",
                done && "border-emerald-500/40 bg-emerald-500/10 text-emerald-500",
                active && "border-primary/50 bg-primary/10 text-primary",
                !done && !active && "border-border text-muted-foreground"
              )}
            >
              {done ? (
                <CheckCircle2 className="h-4 w-4" />
              ) : active ? (
                <Icon className="h-4 w-4" />
              ) : (
                <span className="tabular flex h-4 w-4 items-center justify-center rounded-full bg-muted text-[10px]">
                  {step.key}
                </span>
              )}
              {step.label}
            </motion.div>
            {i < STEPS.length - 1 && <div className="hidden h-px w-8 bg-border sm:block" />}
          </li>
        );
      })}
    </ol>
  );
}

/* ------------------------------------------------------------------ */
/* Dashboard principal                                                 */
/* ------------------------------------------------------------------ */
function Dashboard() {
  const { success, error } = useAppToast();

  const [raw, setRaw] = useState<RawTransaction[]>([]);
  const [rows, setRows] = useState<ClassifiedTransaction[]>([]);
  const [classifying, setClassifying] = useState(false);
  const [validating, setValidating] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [balance, setBalance] = useState<BalanceRow[] | null>(null);
  const [balanceLoading, setBalanceLoading] = useState(false);

  const step: 1 | 2 | 3 = rows.length > 0 ? (rows.every((r) => r.statut === "validated") ? 3 : 2) : raw.length > 0 ? 2 : 1;

  /* ---- Totaux & compteurs ---- */
  const totals = useMemo(() => {
    const debit = rows.reduce((s, t) => s + t.debit, 0);
    const credit = rows.reduce((s, t) => s + t.credit, 0);
    return {
      debit,
      credit,
      solde: credit - debit,
      needsReview: rows.filter((t) => t.statut === "needs_review").length,
      validated: rows.filter((t) => t.statut === "validated").length,
    };
  }, [rows]);

  /* ---- Étape 1 : CSV parsé -> classification immédiate ---- */
  const handleParsed = useCallback(
    async (transactions: RawTransaction[], name: string) => {
      setRaw(transactions);
      void name; // filename affiché par la DropZone elle-même
      setRows([]);
      setBalance(null);
      setClassifying(true);
      try {
        const res = await classifyTransactions(transactions);
        setRows(res.results);
        success({
          title: "Classification terminée",
          description: `${res.summary.auto_validated} auto · ${res.summary.needs_review} à revoir sur ${res.summary.total}`,
        });
      } catch (err) {
        const msg = err instanceof ApiError ? err.detail ?? err.message : String(err);
        error({ title: "Échec de la classification", description: msg });
      } finally {
        setClassifying(false);
      }
    },
    [success, error]
  );

  /* ---- Édition inline du compte PCG ---- */
  const handleEditAccount = useCallback((id: number, compte: string) => {
    setRows((prev) =>
      prev.map((t) =>
        t.id === id
          ? {
              ...t,
              compte_pcg: compte,
              // Une correction manuelle passe en confiance 1.0 mais reste à valider
              confidence: compte ? 1 : t.confidence,
              statut: compte ? "auto_validated" : "needs_review",
            }
          : t
      )
    );
  }, []);

  /* ---- Validation (partie simple -> partie double côté backend) ---- */
  const doValidate = useCallback(
    async (ids: number[]) => {
      const targets = rows.filter(
        (t) => ids.includes(t.id) && t.statut !== "validated" && /^\d{3,6}$/.test(t.compte_pcg)
      );
      if (targets.length === 0) {
        error({
          title: "Rien à valider",
          description: "Sélectionnez des lignes avec un compte PCG valide (3 à 6 chiffres).",
        });
        return;
      }
      setValidating(true);
      try {
        const res = await validateTransactions(
          targets.map((t) => ({
            id: t.id,
            date: t.date,
            libelle: t.libelle,
            debit: t.debit,
            credit: t.credit,
            compte_pcg: t.compte_pcg,
          }))
        );
        const okIds = new Set(targets.map((t) => t.id));
        setRows((prev) => prev.map((t) => (okIds.has(t.id) ? { ...t, statut: "validated" } : t)));
        success({
          title: `${res.nb_validees} écriture(s) validée(s)`,
          description:
            res.nb_rejetees > 0
              ? `${res.nb_rejetees} rejet(s) : ${res.erreurs.map((e) => `#${e.id} ${e.erreur}`).join(" | ")}`
              : "Les écritures en partie double sont enregistrées.",
        });
      } catch (err) {
        const msg = err instanceof ApiError ? err.detail ?? err.message : String(err);
        error({ title: "Échec de la validation", description: msg });
      } finally {
        setValidating(false);
      }
    },
    [rows, error, success]
  );

  /* ---- Balance générale ---- */
  const loadBalance = useCallback(async () => {
    setBalanceLoading(true);
    try {
      const res = await getBalance();
      setBalance(res.rows);
      if (!res.equilibre) {
        error({ title: "Balance déséquilibrée !", description: "Σ Débits ≠ Σ Crédits — vérifiez les écritures." });
      }
    } catch (err) {
      const msg = err instanceof ApiError ? err.detail ?? err.message : String(err);
      error({ title: "Balance indisponible", description: msg });
    } finally {
      setBalanceLoading(false);
    }
  }, [error]);

  /* ---- Export FEC ---- */
  const handleExportFec = useCallback(async () => {
    setExporting(true);
    try {
      const blob = await downloadFec();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "AICCOUNTING_FEC.txt";
      a.click();
      URL.revokeObjectURL(url);
      success({ title: "FEC téléchargé", description: "Fichier des Écritures Comptables au format légal." });
    } catch (err) {
      const msg = err instanceof ApiError ? err.detail ?? err.message : String(err);
      error({ title: "Export FEC impossible", description: msg });
    } finally {
      setExporting(false);
    }
  }, [success, error]);

  const busy = classifying || validating;

  return (
    <main className="mx-auto flex min-h-screen w-full max-w-7xl flex-col gap-6 px-4 py-8 sm:px-6 lg:px-8">
      {/* Header */}
      <header className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight">
            AI<span className="text-primary">CCOUNTING</span>
          </h1>
          <p className="text-sm text-muted-foreground">
            Classification PCG automatisée · validation humaine · export FEC
          </p>
        </div>
        <Stepper current={step} />
      </header>

      {/* KPIs */}
      <section className="grid grid-cols-2 gap-3 md:grid-cols-4">
        {[
          { label: "Lignes importées", value: String(rows.length), icon: FileSpreadsheet },
          { label: "À revoir", value: String(totals.needsReview), icon: AlertTriangle, warn: totals.needsReview > 0 },
          { label: "Solde (Crédit − Débit)", value: formatAmount(totals.solde), icon: Wallet, pos: totals.solde >= 0 },
          { label: "Validées", value: `${totals.validated}/${rows.length}`, icon: CheckCircle2 },
        ].map((kpi) => (
          <Card key={kpi.label} className="border-bg-card">
            <CardContent className="flex items-center gap-3 p-4">
              <div className="rounded-md bg-accent p-2 text-accent-foreground">
                <kpi.icon className={cn("h-4 w-4", kpi.warn && "text-amber-500", kpi.pos && "text-emerald-500")} />
              </div>
              <div className="min-w-0">
                <p className="truncate text-xs text-muted-foreground">{kpi.label}</p>
                <p className="tabular truncate text-lg font-semibold leading-tight">{kpi.value}</p>
              </div>
            </CardContent>
          </Card>
        ))}
      </section>

      {/* Étape 1 : Upload */}
      <Card>
        <CardContent className="p-4 sm:p-6">
          <DropZone
            onParsed={handleParsed}
            onError={(m) => error({ title: "Import impossible", description: m })}
            disabled={busy}
          />
        </CardContent>
      </Card>

      {/* Classification en cours */}
      {classifying && (
        <motion.div
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          className="flex items-center justify-center gap-3 rounded-lg border border-primary/30 bg-primary/5 p-4 text-sm"
        >
          <Loader2 className="h-5 w-5 animate-spin text-primary" />
          Classification LLM des libellés vers le PCG… (Ollama local — RTX&nbsp;5080)
          <Badge variant="outline">{raw.length} ligne(s)</Badge>
        </motion.div>
      )}

      {/* Étape 2 : Validation */}
      {(rows.length > 0 || classifying) && (
        <section className="space-y-3">
          <h2 className="text-sm font-semibold uppercase tracking-wide text-muted-foreground">
            Étape 2 — Validation des imputations
          </h2>
          <ValidationTable
            transactions={rows}
            onEditAccount={handleEditAccount}
            onValidateSelection={(ids) => doValidate(ids)}
            onValidateAll={() => doValidate(rows.map((r) => r.id))}
            busy={busy}
          />
        </section>
      )}

      {/* Étape 3 : Export & balance */}
      <section className="space-y-3">
        <h2 className="text-sm font-semibold uppercase tracking-wide text-muted-foreground">
          Étape 3 — Balance &amp; Export FEC
        </h2>
        <div className="flex flex-wrap gap-2">
          <Button variant="outline" onClick={loadBalance} disabled={balanceLoading}>
            {balanceLoading ? <Loader2 className="animate-spin" /> : <Wallet />}
            Afficher la balance générale
          </Button>
          <Button onClick={handleExportFec} disabled={exporting || totals.validated === 0}>
            {exporting ? <Loader2 className="animate-spin" /> : <Download />}
            Télécharger le FEC
          </Button>
          {totals.validated > 0 && (
            <Badge variant="success" className="self-center">
              {totals.validated} écriture(s) prête(s) pour l&apos;export
            </Badge>
          )}
        </div>

        {balance && balance.length > 0 && (
          <div className="overflow-x-auto rounded-lg border bg-card">
            <Table className="min-w-[640px]">
              <TableHeader>
                <TableRow className="hover:bg-transparent">
                  <TableHead>Compte</TableHead>
                  <TableHead>Libellé</TableHead>
                  <TableHead className="text-right">Total Débit</TableHead>
                  <TableHead className="text-right">Total Crédit</TableHead>
                  <TableHead className="text-right">Solde</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {balance.map((r) => (
                  <TableRow key={r.compte_num}>
                    <TableCell className="tabular font-semibold">{r.compte_num}</TableCell>
                    <TableCell className="text-muted-foreground">{r.compte_lib}</TableCell>
                    <TableCell className="tabular text-right">{formatAmount(r.total_debit)}</TableCell>
                    <TableCell className="tabular text-right">{formatAmount(r.total_credit)}</TableCell>
                    <TableCell
                      className={cn("tabular text-right font-medium", r.solde_debiteur > 0 ? "text-red-400" : "text-emerald-400")}
                    >
                      {r.solde_debiteur > 0
                        ? `D ${formatAmount(r.solde_debiteur)}`
                        : `C ${formatAmount(r.solde_crediteur)}`}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        )}
      </section>

      <footer className="mt-auto pt-6 text-center text-xs text-muted-foreground">
        AICCOUNTING · Phase 2 — moteur comptable déterministe, classification IA locale (données jamais envoyées hors de la machine)
      </footer>
    </main>
  );
}

/* Page par défaut (App Router) — enveloppe le provider de toasts. */
export default function Home() {
  return (
    <AppToastProvider>
      <Dashboard />
    </AppToastProvider>
  );
}
