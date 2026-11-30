"use client";

import * as React from "react";

import { Toast, ToastProvider, ToastViewport } from "@/components/ui/toast";
import { useToast, type ToastExtended } from "@/hooks/use-toast";

type ToastPromiseData = { title: string; description?: string };

interface ToastContextValue {
  toast: (props: ToastExtended) => void;
  dismiss: (id?: string) => void;
  success: (data: ToastPromiseData) => void;
  error: (data: ToastPromiseData) => void;
}

const ToastContext = React.createContext<ToastContextValue | null>(null);

/**
 * Fournisseur de toasts global — à monter dans le layout racine.
 * Usage : const { toast, success, error } = useAppToast();
 */
export function AppToastProvider({ children }: { children: React.ReactNode }) {
  const { toasts, toast, dismiss } = useToast();

  const value = React.useMemo<ToastContextValue>(
    () => ({
      toast,
      dismiss,
      success: (data) => toast({ variant: "success", ...data }),
      error: (data) => toast({ variant: "destructive", ...data }),
    }),
    [toast, dismiss]
  );

  return (
    <ToastProvider swipeDirection="right">
      <ToastContext.Provider value={value}>{children}</ToastContext.Provider>
      {toasts.map((t) => (
        <Toast key={t.id} {...t}>
          <div className="grid gap-1">
            {t.title && <div className="font-semibold text-sm">{t.title}</div>}
            {t.description && <div className="text-sm opacity-90">{t.description}</div>}
          </div>
          <button
            aria-label="Fermer"
            className="ml-4 text-current/60 hover:text-current"
            onClick={() => dismiss(t.id)}
          >
            ✕
          </button>
        </Toast>
      ))}
      <ToastViewport />
    </ToastProvider>
  );
}

export function useAppToast(): ToastContextValue {
  const ctx = React.useContext(ToastContext);
  if (!ctx) throw new Error("useAppToast doit être utilisé dans <AppToastProvider>");
  return ctx;
}
