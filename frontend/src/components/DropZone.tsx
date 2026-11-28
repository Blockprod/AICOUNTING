"use client";

import { useCallback, useState } from "react";
import { motion } from "framer-motion";
import { useDropzone } from "react-dropzone";
import { CheckCircle2, FileUp, Loader2, UploadCloud } from "lucide-react";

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

/**
 * Zone drag-and-drop pour l'upload de CSV bancaires vers
 * POST /api/v1/upload-csv, avec barre de progression et animations Framer Motion.
 */
export function DropZone({ onParsed, onError, disabled }: DropZoneProps) {
  const [phase, setPhase] = useState<Phase>("idle");
  const [progress, setProgress] = useState(0);
  const [fileName, setFileName] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const onDrop = useCallback(
    async (accepted: File[], rejected: unknown[]) => {
      setError(null);
      if (rejected.length > 0) {
        const msg = "Seuls les fichiers .csv sont acceptés.";
        setError(msg);
        onError?.(msg);
        return;
      }
      const file = accepted[0];
      if (!file) return;

      setFileName(file.name);
      setPhase("uploading");
      setProgress(0);

      try {
        const result = await uploadCsv(file, setProgress);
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

  const { getRootProps, getInputProps, isDragActive, open } = useDropzone({
    onDrop,
    disabled: disabled || phase === "uploading",
    maxSize: 10 * 1024 * 1024, // 10 Mo — cohérent avec MAX_UPLOAD_SIZE_MB backend
    multiple: false,
    noClick: true,
    noKeyboard: true,
    accept: { "text/csv": [".csv"] },
  });

  // Propriétés DOM de react-dropzone (onKeyDown conflictuel avec Framer Motion)
  const { onKeyDown: _dzKeyDown, ...domRootProps } = getRootProps();

  return (
    <motion.div
      initial={{ opacity: 0, y: 12 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.35, ease: "easeOut" }}
      className="w-full"
    >
      <div {...domRootProps} className="w-full">
        <motion.div
          whileHover={disabled ? undefined : { scale: 1.005 }}
          animate={
            isDragActive
              ? { boxShadow: "0 0 0 2px hsl(var(--primary) / 0.6)" }
              : { boxShadow: "0 0 0 0px hsl(var(--primary) / 0)" }
          }
          transition={{ type: "spring", stiffness: 300, damping: 25 }}
          className={cn(
            "relative flex min-h-[180px] cursor-pointer flex-col items-center justify-center gap-3 rounded-xl border-2 border-dashed p-8 text-center transition-colors",
            isDragActive
              ? "border-primary bg-primary/5"
              : "border-border bg-card hover:border-primary/50 hover:bg-card/80",
            (disabled || phase === "uploading") && "pointer-events-none opacity-70"
          )}
        >
        <input {...getInputProps()} aria-label="Fichier CSV bancaire" />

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
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation();
                setPhase("idle");
                open();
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
      </div>
    </motion.div>
  );
}
