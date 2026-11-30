"use client";

import { useCallback, useRef, useState } from "react";
import type { DragEvent } from "react";
import { motion } from "framer-motion";
import { AlertTriangle, CheckCircle2, FileUp, Loader2, UploadCloud } from "lucide-react";

import { uploadCsv, ApiError } from "@/lib/api";
import { Progress } from "@/components/ui/progress";
import type { RawTransaction } from "@/types";
import { cn } from "@/lib/utils";

export interface DropZoneProps {
  /** Appelé quand le CSV est parsé avec succès (transactions normalisées). */
  onParsed: (transactions: RawTransaction[], filename: string) => void;
  onError?: (message: string) => void;
  disabled?: boolean;
}

type Phase = "idle" | "uploading" | "done" | "error";

const MAX_SIZE_BYTES = 10 * 1024 * 1024; // 10 Mo — cohérent avec MAX_UPLOAD_SIZE_MB backend

/**
 * Zone drag-and-drop ET clic pour l'upload de CSV bancaires vers
 * POST /api/v1/upload-csv, avec barre de progression et animations Framer Motion.
 *
 * Le clic et le drag & drop passent par la MÊME fonction `handleFile`
 * (factorisation), et l'input caché est toujours monté (jamais conditionnel).
 */
export function DropZone({ onParsed, onError, disabled }: DropZoneProps) {
  const [phase, setPhase] = useState<Phase>("idle");
  const [progress, setProgress] = useState(0);
  const [fileName, setFileName] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  // Anomalies non bloquantes renvoyées par le parsing (lignes ignorées, etc.).
  const [warnings, setWarnings] = useState<string[]>([]);
  const [isDragActive, setIsDragActive] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);

  /** Chemin unique pour la sélection de fichier : clic ET drag & drop. */
  const handleFile = useCallback(
    async (file: File): Promise<void> => {
      setError(null);
      setWarnings([]);
      if (!/\.(csv|txt)$/i.test(file.name)) {
        const msg = "Seuls les fichiers .csv sont acceptés.";
        setError(msg);
        setPhase("error");
        onError?.(msg);
        return;
      }
      if (file.size > MAX_SIZE_BYTES) {
        const msg = "Fichier trop volumineux (max 10 Mo).";
        setError(msg);
        setPhase("error");
        onError?.(msg);
        return;
      }

      setFileName(file.name);
      setPhase("uploading");
      setProgress(0);

      try {
        const result = await uploadCsv(file, setProgress);
        setWarnings(result.warnings ?? []);
        setPhase("done");
        onParsed(result.transactions, result.filename);
      } catch (err) {
        const msg = err instanceof ApiError ? err.detail ?? err.message : String(err);
        setPhase("error");
        setError(msg);
        onError?.(msg);
      }
    },
    [onParsed, onError]
  );

  const isInteractionDisabled = disabled || phase === "uploading";

  const openPicker = useCallback((): void => {
    if (!isInteractionDisabled) {
      inputRef.current?.click();
    }
  }, [isInteractionDisabled]);

  const onDrop = useCallback(
    (e: DragEvent<HTMLDivElement>) => {
      e.preventDefault();
      e.stopPropagation();
      setIsDragActive(false);
      if (isInteractionDisabled) return;
      const files = Array.from(e.dataTransfer.files);
      const csv = files.find((f) => /\.(csv|txt)$/i.test(f.name)) ?? files[0];
      if (csv) void handleFile(csv);
    },
    [handleFile, isInteractionDisabled]
  );

  return (
    <motion.div
      initial={{ opacity: 0, y: 12 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.35, ease: "easeOut" }}
      className="w-full"
    >
      {/* Input file TOUJOURS monté (hors de tout état conditionnel) */}
      <input
        ref={inputRef}
        type="file"
        accept=".csv,.txt,text/csv,text/plain"
        className="hidden"
        tabIndex={-1}
        onClick={(e) => e.stopPropagation()}
        onChange={(e) => {
          const f = e.target.files?.[0];
          if (f) void handleFile(f);
          e.target.value = ""; // reset OBLIGATOIRE (re-sélection du même fichier)
        }}
      />

      <motion.div
        role="button"
        tabIndex={isInteractionDisabled ? -1 : 0}
        aria-label="Parcourir pour sélectionner un relevé CSV"
        aria-disabled={isInteractionDisabled}
        onClick={openPicker}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            openPicker();
          }
        }}
        onDragEnter={(e) => {
          e.preventDefault();
          e.stopPropagation();
          if (!isInteractionDisabled) setIsDragActive(true);
        }}
        onDragOver={(e) => {
          e.preventDefault();
          e.stopPropagation();
          if (!isInteractionDisabled) setIsDragActive(true);
        }}
        onDragLeave={(e) => {
          e.preventDefault();
          e.stopPropagation();
          if (!e.currentTarget.contains(e.relatedTarget as Node | null)) {
            setIsDragActive(false);
          }
        }}
        onDrop={onDrop}
        whileHover={disabled ? undefined : { scale: 1.005 }}
        animate={
          isDragActive
            ? { boxShadow: "0 0 0 2px hsl(var(--primary) / 0.6)" }
            : { boxShadow: "0 0 0 0px hsl(var(--primary) / 0)" }
        }
        transition={{ type: "spring", stiffness: 300, damping: 25 }}
        className={cn(
          "relative flex min-h-[180px] w-full cursor-pointer flex-col items-center justify-center gap-3 rounded-xl border-2 border-dashed p-8 text-center transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-primary/60",
          isDragActive
            ? "border-primary bg-primary/5"
            : "border-border bg-card hover:border-primary/50 hover:bg-card/80",
          isInteractionDisabled && "pointer-events-none opacity-70"
        )}
      >

        {phase === "uploading" ? (
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            className="flex w-full max-w-sm flex-col items-center gap-3"
          >
            <Loader2 className="h-8 w-8 animate-spin text-primary" />
            <p className="text-sm font-medium">Envoi de «&nbsp;{fileName}&nbsp;»…</p>
            <Progress value={progress} className="h-2 w-full" aria-label="Progression de l'upload" />
            <p className="tabular text-xs text-muted-foreground">{progress}%</p>
          </motion.div>
        ) : phase === "done" ? (
          <motion.div
            initial={{ opacity: 0, scale: 0.9 }}
            animate={{ opacity: 1, scale: 1 }}
            className="flex flex-col items-center gap-2"
          >
            <CheckCircle2 className="h-9 w-9 text-emerald-500" />
            <p className="text-sm font-semibold text-emerald-500">«&nbsp;{fileName}&nbsp;» importé ✔</p>
            {warnings.length > 0 && (
              <div
                role="alert"
                className="max-w-lg rounded-md border border-amber-500/40 bg-amber-500/5 px-3 py-2 text-left text-xs text-amber-600"
                onClick={(e) => e.stopPropagation()}
              >
                <p className="mb-1 flex items-center gap-1 font-semibold">
                  <AlertTriangle className="h-3.5 w-3.5" />
                  {warnings.length} anomalie(s) dans le fichier — à vérifier
                </p>
                <ul className="list-disc space-y-0.5 pl-4">
                  {warnings.slice(0, 5).map((w) => (
                    <li key={w}>{w}</li>
                  ))}
                </ul>
                {warnings.length > 5 && <p className="mt-1">… et {warnings.length - 5} autre(s).</p>}
              </div>
            )}
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation();
                setPhase("idle");
                setError(null);
                setWarnings([]);
                openPicker();
              }}
              className="mt-1 inline-flex items-center gap-1 text-xs text-primary underline-offset-4 hover:underline"
            >
              <FileUp className="h-3.5 w-3.5" /> Importer un autre fichier
            </button>
          </motion.div>
        ) : (
          <>
            <motion.div
              animate={isDragActive ? { y: -6 } : { y: 0 }}
              transition={{ type: "spring", stiffness: 400, damping: 18 }}
            >
              <UploadCloud className={cn("h-10 w-10", isDragActive ? "text-primary" : "text-muted-foreground")} />
            </motion.div>
            <div>
              <p className="text-sm font-medium">
                {isDragActive
                  ? "Déposez le fichier ici…"
                  : "Glissez-déposez votre relevé CSV ici, ou cliquez pour parcourir"}
              </p>
              <p className="mt-1 text-xs text-muted-foreground">
                Format attendu : colonnes Date ; Libellé ; Débit ; Crédit — UTF-8, séparateur « ; » (max 10&nbsp;Mo)
              </p>
            </div>
            {phase === "error" && error && (
              <motion.p
                initial={{ opacity: 0 }}
                animate={{ opacity: 1 }}
                className="max-w-md text-xs font-medium text-red-500"
                role="alert"
              >
                {error}
              </motion.p>
            )}
          </>
        )}
      </motion.div>
    </motion.div>
  );
}
