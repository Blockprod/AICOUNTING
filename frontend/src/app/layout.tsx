import type { Metadata, Viewport } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "AICCOUNTING — Comptabilité automatisée IA",
  description:
    "Classification PCG des relevés bancaires via LLM local (Ollama), validation humaine et export FEC.",
};

export const viewport: Viewport = {
  themeColor: "#09090b",
  width: "device-width",
  initialScale: 1,
};

/**
 * Layout racine — thème sombre par défaut (classe .dark sur <html>),
 * police système Inter-like pour un rendu premium façon Linear/Vercel.
 */
export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="fr" className="dark" suppressHydrationWarning>
      <body
        className="min-h-screen bg-background font-sans text-foreground"
        style={{
          fontFamily:
            "Inter, -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif",
        }}
      >
        {children}
      </body>
    </html>
  );
}
