"use client";

/**
 * AICOUNTING — Panneau « Informations société » (branding « page patron »).
 *
 * Carte placée AU-DESSUS de la section « Étape 4 — Documents INPI » :
 * - champs identité société (nom, forme juridique, capital, adresse, ville,
 *   RCS, SIRET, N° TVA, dirigeant) ;
 * - upload logo PNG/JPEG/SVG -> data URI base64 (garde client 1 Mo AVANT envoi,
 *   le backend rejette > 1 Mo en 422) + aperçu 48px + bouton « Retirer le logo » ;
 * - au montage : GET /api/v1/documents/company -> pré-remplissage ;
 * - « Enregistrer » : POST -> ces infos sont injectées par le backend dans
 *   l'aperçu HTML (en-tête page 1) et les PDF (en-tête/pied répétés, pagination).
 *
 * Thème sombre conservé : Card / Button existants, inputs style border-input.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { Loader2, Save, Trash2, Upload } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { useAppToast } from "@/components/ui/toaster";
import { ApiError, getCompany, setCompany } from "@/lib/api";
import type { CompanyInfo } from "@/types";

/** Garde client : data URI du logo limitée à ~1 Mo (miroir du validator backend). */
const MAX_LOGO_BYTES = 1_000_000;

const EMPTY_FORM: CompanyInfo = {
  name: "",
  legal_form: "SAS",
  capital: "",
  address: "",
  city: "",
  rcs: "",
  siret: "",
  vat_number: "",
  manager: "",
  logo_data_uri: "",
};

interface FieldDef {
  key: keyof Omit<CompanyInfo, "logo_data_uri">;
  label: string;
  placeholder: string;
}

const FIELDS: FieldDef[] = [
  { key: "name", label: "Nom de la société", placeholder: "MA SOCIETE" },
  { key: "legal_form", label: "Forme juridique", placeholder: "SAS / SARL / EURL…" },
  { key: "capital", label: "Capital social (€)", placeholder: "1 000.00" },
  { key: "address", label: "Adresse du siège", placeholder: "1 rue de l'Exemple" },
  { key: "city", label: "Ville", placeholder: "Paris" },
  { key: "rcs", label: "RCS", placeholder: "B 123 456 789" },
  { key: "siret", label: "SIRET", placeholder: "123 456 789 00012" },
  { key: "vat_number", label: "N° TVA intracom.", placeholder: "FR12345678901" },
  { key: "manager", label: "Dirigeant", placeholder: "Le Président" },
];

const inputClass =
  "h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm " +
  "text-foreground shadow-sm transition-colors placeholder:text-muted-foreground " +
  "focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring";

export function CompanyInfoPanel() {
  const { toast, success, error } = useAppToast();
  const [form, setForm] = useState<CompanyInfo>(EMPTY_FORM);
  const [loading, setLoading] = useState<boolean>(true);
  const [saving, setSaving] = useState<boolean>(false);
  const fileRef = useRef<HTMLInputElement>(null);

  /* Pré-remplissage au montage : GET /api/v1/documents/company. */
  useEffect(() => {
    let cancelled = false;
    getCompany()
      .then((res) => {
        if (!cancelled && res.company) setForm({ ...EMPTY_FORM, ...res.company });
      })
      .catch((err: unknown) => {
        // Backend injoignable / endpoint absent : formulaire vierge, sans bloquer l'UI.
        if (!cancelled) {
          console.warn("[company] pré-remplissage indisponible :", err);
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const setField = useCallback(
    (key: keyof CompanyInfo, value: string): void => {
      setForm((prev) => ({ ...prev, [key]: value }));
    },
    []
  );

  /** Logo -> data URI base64, avec garde 1 Mo côté client AVANT tout envoi. */
  const onLogoFile = useCallback(
    (file: File | undefined): void => {
      if (!file) return;
      if (!/^image\/(png|jpeg|svg\+xml)$/.test(file.type)) {
        error({ title: "Format non supporté", description: "Utilisez un PNG, JPEG ou SVG." });
        return;
      }
      const reader = new FileReader();
      reader.onload = (): void => {
        const uri = typeof reader.result === "string" ? reader.result : "";
        // Estimation de la taille de la data URI (base64 ≈ 4/3 des octets + entête).
        const approxBytes = Math.ceil(uri.length);
        if (approxBytes > MAX_LOGO_BYTES) {
          error({
            title: "Logo trop volumineux",
            description: `La data URI dépasse 1 Mo (${Math.round(approxBytes / 1024)} Ko). Choisissez une image plus légère.`,
          });
          return;
        }
        setField("logo_data_uri", uri);
        toast({
          title: "Logo chargé",
          description: "Pensez à cliquer « Enregistrer » pour brander vos documents.",
        });
      };
      reader.onerror = (): void => {
        error({ title: "Lecture impossible", description: "Le fichier n'a pas pu être lu." });
      };
      reader.readAsDataURL(file);
    },
    [error, setField, toast]
  );

  const onSave = useCallback(async (): Promise<void> => {
    if (!form.name.trim()) {
      error({ title: "Nom requis", description: "Indiquez le nom de la société avant d'enregistrer." });
      return;
    }
    setSaving(true);
    try {
      await setCompany({ ...form, name: form.name.trim() });
      success({
        title: "Informations société enregistrées",
        description: "Informations société enregistrées — vos documents sont désormais brandés",
      });
    } catch (err: unknown) {
      const detail = err instanceof ApiError ? err.detail : undefined;
      error({
        title: "Enregistrement impossible",
        description: detail ?? (err instanceof Error ? err.message : "Erreur inconnue."),
      });
    } finally {
      setSaving(false);
    }
  }, [error, form, success]);

  return (
    <Card className="border-bg-card">
      <CardHeader className="pb-3">
        <CardTitle className="text-base">Informations société</CardTitle>
        <CardDescription>
          En-tête et pied de page « page patron » répétés sur chaque page de vos
          documents INPI (aperçu HTML et PDF téléchargés).
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        {loading ? (
          <div className="flex items-center gap-2 text-sm text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" />
            Chargement des informations société…
          </div>
        ) : (
          <>
            {/* Zone logo */}
            <div className="flex flex-wrap items-center gap-4 rounded-md border border-input p-3">
              <input
                ref={fileRef}
                type="file"
                accept="image/png,image/jpeg,image/svg+xml"
                className="hidden"
                onChange={(e) => {
                  onLogoFile(e.target.files?.[0]);
                  e.target.value = ""; // permet de re-sélectionner le même fichier
                }}
              />
              {form.logo_data_uri ? (
                <>
                  <img
                    src={form.logo_data_uri}
                    alt="Logo société"
                    className="h-12 w-12 rounded object-contain bg-white p-1"
                  />
                  <div className="flex gap-2">
                    <Button variant="outline" size="sm" onClick={() => fileRef.current?.click()}>
                      <Upload className="mr-1 h-3.5 w-3.5" /> Changer
                    </Button>
                    <Button
                      variant="ghost"
                      size="sm"
                      onClick={() => setField("logo_data_uri", "")}
                    >
                      <Trash2 className="mr-1 h-3.5 w-3.5" /> Retirer le logo
                    </Button>
                  </div>
                </>
              ) : (
                <>
                  <div className="flex h-12 w-12 items-center justify-center rounded bg-muted text-[10px] text-muted-foreground">
                    48px
                  </div>
                  <Button variant="outline" size="sm" onClick={() => fileRef.current?.click()}>
                    <Upload className="mr-1 h-3.5 w-3.5" /> Ajouter un logo (PNG / JPEG / SVG)
                  </Button>
                  <span className="text-xs text-muted-foreground">max 1 Mo</span>
                </>
              )}
            </div>

            {/* Champs identité */}
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
              {FIELDS.map((f) => (
                <label key={f.key} className="space-y-1">
                  <span className="text-xs font-medium text-muted-foreground">{f.label}</span>
                  <input
                    className={inputClass}
                    value={form[f.key]}
                    placeholder={f.placeholder}
                    onChange={(e) => setField(f.key, e.target.value)}
                  />
                </label>
              ))}
            </div>

            <div className="flex items-center justify-between gap-3 pt-1">
              <p className="text-xs text-muted-foreground">
                L'en-tête (logo + nom + coordonnées) et le pied légal avec pagination
                « Page N/M » apparaîtront sur toutes les pages des PDF.
              </p>
              <Button onClick={onSave} disabled={saving || loading}>
                {saving ? (
                  <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                ) : (
                  <Save className="mr-2 h-4 w-4" />
                )}
                {saving ? "Enregistrement…" : "Enregistrer"}
              </Button>
            </div>
          </>
        )}
      </CardContent>
    </Card>
  );
}
