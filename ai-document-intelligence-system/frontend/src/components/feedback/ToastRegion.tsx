"use client";

import { AlertCircle, CheckCircle2, Info, TriangleAlert, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";

export type ToastVariant = "success" | "error" | "warning" | "info";

export interface ToastItem {
  id: string;
  variant: ToastVariant;
  title: string;
  description?: string;
  durationMs: number;
}

interface ToastRegionProps {
  toasts: ToastItem[];
  onDismiss: (id: string) => void;
}

const VARIANT_META: Record<
  ToastVariant,
  {
    container: string;
    icon: typeof CheckCircle2;
    iconClass: string;
    label: string;
  }
> = {
  success: {
    container: "bg-[#ECFDF5] border-[#A7F3D0] text-[#065F46]",
    icon: CheckCircle2,
    iconClass: "text-[#15803D]",
    label: "Success",
  },
  error: {
    container: "bg-[#FEF2F2] border-[#FECACA] text-[#991B1B]",
    icon: AlertCircle,
    iconClass: "text-[#DC2626]",
    label: "Error",
  },
  warning: {
    container: "bg-[#FFFBEB] border-[#FDE68A] text-[#92400E]",
    icon: TriangleAlert,
    iconClass: "text-[#D97706]",
    label: "Warning",
  },
  info: {
    container: "bg-[#EFF6FF] border-[#BFDBFE] text-[#1E40AF]",
    icon: Info,
    iconClass: "text-[#0284C7]",
    label: "Notice",
  },
};

function ToastCard({ toast, onDismiss }: { toast: ToastItem; onDismiss: (id: string) => void }) {
  const [paused, setPaused] = useState(false);
  const remainingRef = useRef<number>(toast.durationMs);
  const startedAtRef = useRef<number>(Date.now());
  const meta = VARIANT_META[toast.variant];
  const Icon = meta.icon;

  useEffect(() => {
    if (toast.durationMs <= 0 || paused) return;

    startedAtRef.current = Date.now();
    const timer = window.setTimeout(() => {
      onDismiss(toast.id);
    }, Math.max(remainingRef.current, 250));

    return () => {
      window.clearTimeout(timer);
      const elapsed = Date.now() - startedAtRef.current;
      remainingRef.current = Math.max(0, remainingRef.current - elapsed);
    };
  }, [onDismiss, paused, toast.durationMs, toast.id]);

  return (
    <div
      role="status"
      aria-live="polite"
      onMouseEnter={() => setPaused(true)}
      onMouseLeave={() => setPaused(false)}
      onFocusCapture={() => setPaused(true)}
      onBlurCapture={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
          setPaused(false);
        }
      }}
      className={[
        "pointer-events-auto flex w-full max-w-sm items-start gap-3 rounded-[12px] border p-4 shadow-lg transition-colors",
        meta.container,
      ].join(" ")}
    >
      <Icon className={`mt-0.5 h-5 w-5 shrink-0 ${meta.iconClass}`} aria-hidden="true" />
      <div className="min-w-0 flex-1">
        <p className="text-sm font-semibold leading-snug">{toast.title}</p>
        {toast.description ? (
          <p className="mt-1 text-sm opacity-90 leading-relaxed break-words">{toast.description}</p>
        ) : null}
      </div>
      <button
        type="button"
        onClick={() => onDismiss(toast.id)}
        aria-label={`Dismiss ${meta.label.toLowerCase()} notification`}
        className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-lg hover:bg-black/5 transition-colors cursor-pointer"
      >
        <X className="h-4 w-4" aria-hidden="true" />
      </button>
    </div>
  );
}

export function ToastRegion({ toasts, onDismiss }: ToastRegionProps) {
  const regionRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const el = regionRef.current as (HTMLDivElement & {
      showPopover?: () => void;
      hidePopover?: () => void;
    }) | null;
    if (!el || typeof el.showPopover !== "function" || typeof el.hidePopover !== "function") {
      return;
    }
    try {
      if (toasts.length > 0) {
        if (el.matches(":popover-open")) {
          el.hidePopover();
        }
        el.showPopover();
      } else if (toasts.length === 0 && el.matches(":popover-open")) {
        el.hidePopover();
      }
    } catch {
      // Fall back to standard fixed overlay if popover API is unavailable in the browser.
    }
  }, [toasts]);

  const popoverProps: Record<string, string> = {
    popover: "manual",
  };

  return (
    <div
      ref={regionRef}
      aria-label="Notifications"
      className="toast-popover fixed bottom-4 right-4 z-50 m-0 flex max-w-[calc(100vw-2rem)] flex-col gap-3 bg-transparent p-0 border-0 pointer-events-none"
      {...popoverProps}
    >
      {toasts.map((toast) => (
        <ToastCard key={toast.id} toast={toast} onDismiss={onDismiss} />
      ))}
    </div>
  );
}
