"use client";

import { useCallback, useRef, useState } from "react";
import { motion } from "framer-motion";
import {
  Eye,
  FileText,
  Loader2,
  Printer,
  ShieldCheck,
  X,
} from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { useAppToast } from "@/components/ui/toaster";
import { ApiError, downloadBlob, getDocumentBlob, getDocumentHtml } from "@/lib/api";
import { cn } from "@/lib/utils";

/* ------------------------------------------------------------------ */
/* ÉTAPE 4 — Documents INPI : prévisualisation HTML inline + PDF       */
/* ------------------------------------------------------------------ */

interface DocDef {
  slug: string;
  title: string;
  description: string;
  filename: string; // base du nom de fichier téléchargé (sans extension)
  icon: typeof FileText;
}

/** Documents 1 à 4 : prévisualisation HTML + téléchargement PDF. */
const DOCUMENTS: readonly DocDef[] = [
  {
    slug: "balance-sheet",
    title: "Bilan",
    description: "Actif / Passif au format A4 imprimable.",
    filename: "bilan",
    icon: FileText,
  },
  {
    slug: "income-statement",
    title: "Compte de résultat",
    description: "Produits, charges et solde intermédiaire de gestion.",
    filename: "compte_resultat",
    icon: FileText,
  },
  {
    slug: "pv-ag",
    title: "PV d'assemblée générale",
    description: "Procès-verbal d'AG avec résolutions.",
    filename: "pv_ag",
    icon: FileText,
  },
  {
    slug: "confidentiality",
    title: "Mention de confidentialité",
    description: "Déclaration de confidentialité du dossier.",
    filename: "confidentialite",
    icon: ShieldCheck,
  },
] as const;

type BusyAction = "preview" | "pdf" | "print";

export function DocumentsPanel() {
  const { toast, success, error } = useAppToast();

  const [busy, setBusy] = useState<{ slug: string; action: BusyAction } | null>(null);
  const [previewSlug, setPreviewSlug] = useState<string | null>(null);
  const [previewHtml, setPreviewHtml] = useState<string>("");
  const previewRef = useRef<HTMLIFrameElement>(null);

  const isLoading = useCallback(
    (slug: string, action: BusyAction): boolean =>
      busy?.slug === slug && busy?.action === action,
    [busy]
  );

  /* ---- Prévisualiser : fetch HTML -> iframe sandbox inline ---- */
  const handlePreview = useCallback(
    async (doc: DocDef) => {
      // Bascule : re-cliquer ferme la prévisualisation du même document.
      if (previewSlug === doc.slug) {
        setPreviewSlug(null);
        setPreviewHtml("");
        return;
      }
      setBusy({ slug: doc.slug, action: "preview" });
      try {
        const html = await getDocumentHtml(doc.slug);
        setPreviewHtml(html);
        setPreviewSlug(doc.slug);
      } catch (err) {
        const msg = err instanceof ApiError ? err.detail ?? err.message : String(err);
        error({ title: `Prévisualisation impossible (${doc.title})`, description: msg });
      } finally {
        setBusy(null);
      }
    },
    [previewSlug, error]
  );

  const closePreview = useCallback(() => {
    setPreviewSlug(null);
    setPreviewHtml("");
  }, []);

  /* ---- Imprimer / Enregistrer en PDF via le navigateur ---- */
  /* Zéro dépendance backend : ouvre la prévisualisation HTML puis
     iframe.contentWindow.print() -> dialogue d'impression du navigateur
     (« Enregistrer au format PDF »). */
  const handlePrint = useCallback(
    async (doc: DocDef) => {
      setBusy({ slug: doc.slug, action: "print" });
      try {
        let html = previewSlug === doc.slug ? previewHtml : "";
        if (!html) {
          html = await getDocumentHtml(doc.slug);
          setPreviewHtml(html);
          setPreviewSlug(doc.slug);
        }
        toast({
          title: "Dans la fenêtre d'impression, choisissez « Enregistrer en PDF »",
          description: `Impression du document « ${doc.title} » depuis le navigateur.`,
        });
        // Laisser React monter l'iframe (ou mettre à jour srcDoc) avant print().
        window.setTimeout(() => {
          const win = previewRef.current?.contentWindow;
          if (win) {
            win.focus();
            win.print();
          } else {
            error({
              title: "Impression impossible",
              description: "La prévisualisation n'est pas prête, réessayez.",
            });
          }
        }, 300);
      } catch (err) {
        const msg = err instanceof ApiError ? err.detail ?? err.message : String(err);
        error({ title: `Impression impossible (${doc.title})`, description: msg });
      } finally {
        setBusy(null);
      }
    },
    [previewSlug, previewHtml, toast, error]
  );

  /* ---- Télécharger PDF (fallback HTML si GTK3/WeasyPrint absents) ---- */
  const handleDownloadPdf = useCallback(
    async (slug: string, basename: string) => {
      setBusy({ slug, action: "pdf" });
      try {
        const { blob, contentType } = await getDocumentBlob(slug, "pdf");
        if (contentType.includes("application/pdf")) {
          downloadBlob(blob, `${basename}.pdf`);
          success({
            title: "PDF téléchargé",
            description: `${basename}.pdf enregistré.`,
          });
        } else {
          // Fallback backend : WeasyPrint/GTK3 indisponible -> HTML renvoyé.
          downloadBlob(blob, `${basename}.html`);
          toast({
            title: "PDF indisponible sur ce système (GTK3)",
            description:
              "PDF indisponible sur ce système (GTK3) : téléchargement HTML fourni.",
          });
        }
      } catch (err) {
        if (err instanceof ApiError && err.status === 503) {
          error({
            title: "Export PDF indisponible",
            description: "Export PDF indisponible (WeasyPrint/GTK3).",
          });
        } else {
          const msg = err instanceof ApiError ? err.detail ?? err.message : String(err);
          error({ title: "Téléchargement impossible", description: msg });
        }
      } finally {
        setBusy(null);
      }
    },
    [toast, success, error]
  );

  const previewDoc = DOCUMENTS.find((d) => d.slug === previewSlug) ?? null;

  return (
    <div className="space-y-3">
      {/* Cartes des documents 1 à 4 */}
      <div className="grid gap-3 sm:grid-cols-2">
        {DOCUMENTS.map((doc) => {
          const Icon = doc.icon;
          const previewing = isLoading(doc.slug, "preview");
          const downloading = isLoading(doc.slug, "pdf");
          const printing = isLoading(doc.slug, "print");
          const isShown = previewSlug === doc.slug;
          return (
            <Card key={doc.slug} className="border-bg-card">
              <CardContent className="flex flex-col gap-3 p-4">
                <div className="flex items-start justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <div className="rounded-md bg-accent p-2 text-accent-foreground">
                      <Icon className="h-4 w-4" />
                    </div>
                    <div className="min-w-0">
                      <p className="truncate text-sm font-semibold">{doc.title}</p>
                      <p className="text-xs text-muted-foreground">{doc.description}</p>
                    </div>
                  </div>
                  {isShown && <Badge variant="success">Aperçu actif</Badge>}
                </div>
                <div className="flex flex-wrap gap-2">
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => void handlePreview(doc)}
                    disabled={previewing || downloading || printing}
                  >
                    {previewing ? (
                      <Loader2 className="animate-spin" />
                    ) : isShown ? (
                      <X />
                    ) : (
                      <Eye />
                    )}
                    {isShown ? "Masquer l'aperçu" : "Prévisualiser"}
                  </Button>
                  <Button
                    size="sm"
                    onClick={() => void handleDownloadPdf(doc.slug, doc.filename)}
                    disabled={previewing || downloading || printing}
                  >
                    {downloading ? <Loader2 className="animate-spin" /> : <FileText />}
                    Télécharger PDF
                  </Button>
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => void handlePrint(doc)}
                    disabled={previewing || downloading || printing}
                    title="Ouvre la prévisualisation puis le dialogue d'impression du navigateur"
                  >
                    {printing ? <Loader2 className="animate-spin" /> : <Printer />}
                    Imprimer / PDF navigateur
                  </Button>
                </div>
              </CardContent>
            </Card>
          );
        })}
      </div>

      {/* Prévisualisation HTML inline (iframe sandboxée, rendu A4) */}
      {previewDoc && (
        <motion.div
          initial={{ opacity: 0, y: 8 }}
          animate={{ opacity: 1, y: 0 }}
          className="space-y-2"
        >
          <div className="flex items-center justify-between">
            <h3 className="text-sm font-semibold text-muted-foreground">
              Aperçu — {previewDoc.title}
            </h3>
            <Button variant="ghost" size="sm" onClick={closePreview}>
              <X />
              Fermer la prévisualisation
            </Button>
          </div>
          <iframe
            ref={previewRef}
            title={`Prévisualisation ${previewDoc.title}`}
            // Pas de « allow-scripts » (S3.2) : combiné à « allow-same-origin »,
            // il annulait le bac à sable (le document pouvait exécuter du code
            // avec l'origine de l'application). Les documents n'ont aucun
            // script ; l'impression est déclenchée par la page parente.
            sandbox="allow-same-origin allow-modals allow-popups"
            srcDoc={previewHtml}
            className={cn(
              "h-[70vh] w-full rounded-lg border bg-white shadow-inner"
            )}
          />
        </motion.div>
      )}
    </div>
  );
}
