"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";

import { ToastRegion, type ToastItem, type ToastVariant } from "@/components/feedback/ToastRegion";
import { getActiveModalCount, subscribeModalOpenCount } from "@/components/ui/Modal";

export interface ToastInput {
  title: string;
  description?: string;
  durationMs?: number;
}

export interface ToastContextValue {
  notify: (variant: ToastVariant, input: string | ToastInput, description?: string) => void;
  success: (input: string | ToastInput, description?: string) => void;
  error: (input: string | ToastInput, description?: string) => void;
  warning: (input: string | ToastInput, description?: string) => void;
  info: (input: string | ToastInput, description?: string) => void;
  dismiss: (id: string) => void;
  clearAll: () => void;
}

const ToastContext = createContext<ToastContextValue | null>(null);

const DEFAULT_DURATIONS: Record<ToastVariant, number> = {
  success: 4500,
  info: 5000,
  warning: 6500,
  error: 0,
};

function createToastId(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `toast-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
}

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<ToastItem[]>([]);
  const queuedWhileModalOpenRef = useRef<ToastItem[]>([]);

  useEffect(() => {
    return subscribeModalOpenCount((openCount) => {
      if (openCount === 0 && queuedWhileModalOpenRef.current.length > 0) {
        const queued = queuedWhileModalOpenRef.current;
        queuedWhileModalOpenRef.current = [];
        setToasts((prev) => [...prev, ...queued].slice(-5));
      }
    });
  }, []);

  const dismiss = useCallback((id: string) => {
    setToasts((prev) => prev.filter((item) => item.id !== id));
  }, []);

  const clearAll = useCallback(() => {
    queuedWhileModalOpenRef.current = [];
    setToasts([]);
  }, []);

  const notify = useCallback(
    (variant: ToastVariant, input: string | ToastInput, description?: string) => {
      const normalized: ToastInput =
        typeof input === "string" ? { title: input, description } : input;

      const item: ToastItem = {
        id: createToastId(),
        variant,
        title: normalized.title,
        description: normalized.description ?? description,
        durationMs: normalized.durationMs ?? DEFAULT_DURATIONS[variant],
      };

      if (getActiveModalCount() > 0) {
        queuedWhileModalOpenRef.current = [...queuedWhileModalOpenRef.current, item].slice(-5);
        return;
      }

      setToasts((prev) => [...prev, item].slice(-5));
    },
    []
  );

  const value = useMemo<ToastContextValue>(
    () => ({
      notify,
      success: (input, description) => notify("success", input, description),
      error: (input, description) => notify("error", input, description),
      warning: (input, description) => notify("warning", input, description),
      info: (input, description) => notify("info", input, description),
      dismiss,
      clearAll,
    }),
    [clearAll, dismiss, notify]
  );

  return (
    <ToastContext.Provider value={value}>
      {children}
      <ToastRegion toasts={toasts} onDismiss={dismiss} />
    </ToastContext.Provider>
  );
}

export function useToast(): ToastContextValue {
  const context = useContext(ToastContext);
  if (!context) {
    throw new Error("useToast must be used within a ToastProvider.");
  }
  return context;
}
