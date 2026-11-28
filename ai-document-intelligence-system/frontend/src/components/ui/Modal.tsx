"use client";

import { X } from "lucide-react";
import { useEffect, useId, useRef, type PointerEvent as ReactPointerEvent, type ReactNode } from "react";

const modalListeners = new Set<(openCount: number) => void>();
let activeModalCount = 0;

export function getActiveModalCount(): number {
  return activeModalCount;
}

export function subscribeModalOpenCount(listener: (openCount: number) => void): () => void {
  modalListeners.add(listener);
  return () => {
    modalListeners.delete(listener);
  };
}

function updateModalOpenCount(delta: number): void {
  activeModalCount = Math.max(0, activeModalCount + delta);
  modalListeners.forEach((listener) => listener(activeModalCount));
}

export interface ModalProps {
  open: boolean;
  onClose: (returnValue?: string) => void;
  title: string;
  description?: string;
  size?: "sm" | "md" | "lg" | "xl";
  closeOnBackdropClick?: boolean;
  children: ReactNode;
  footer?: ReactNode;
}

const SIZE_CLASSES: Record<NonNullable<ModalProps["size"]>, string> = {
  sm: "max-w-md",
  md: "max-w-lg",
  lg: "max-w-2xl",
  xl: "max-w-4xl",
};

export function Modal({
  open,
  onClose,
  title,
  description,
  size = "md",
  closeOnBackdropClick = true,
  children,
  footer,
}: ModalProps) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const pointerStartedOnBackdropRef = useRef(false);
  const titleId = useId();
  const descriptionId = useId();
  const wasOpenRef = useRef(false);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;

    if (open && !dialog.open) {
      dialog.showModal();
      if (!wasOpenRef.current) {
        wasOpenRef.current = true;
        updateModalOpenCount(1);
      }
    } else if (!open && dialog.open) {
      dialog.close();
      if (wasOpenRef.current) {
        wasOpenRef.current = false;
        updateModalOpenCount(-1);
      }
    }
  }, [open]);

  useEffect(() => {
    return () => {
      if (wasOpenRef.current) {
        wasOpenRef.current = false;
        updateModalOpenCount(-1);
      }
    };
  }, []);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;

    const handleClose = () => {
      const value = dialog.returnValue;
      dialog.returnValue = "";
      if (wasOpenRef.current) {
        wasOpenRef.current = false;
        updateModalOpenCount(-1);
      }
      onClose(value);
    };

    dialog.addEventListener("close", handleClose);
    return () => dialog.removeEventListener("close", handleClose);
  }, [onClose]);

  const handleBackdropPointerDown = (event: ReactPointerEvent<HTMLDialogElement>) => {
    if (!closeOnBackdropClick) return;
    pointerStartedOnBackdropRef.current = event.target === dialogRef.current;
  };

  const handleBackdropClick = (event: React.MouseEvent<HTMLDialogElement>) => {
    const dialog = dialogRef.current;
    if (!closeOnBackdropClick || !dialog || !pointerStartedOnBackdropRef.current) {
      pointerStartedOnBackdropRef.current = false;
      return;
    }
    pointerStartedOnBackdropRef.current = false;
    if (event.target === dialog) {
      dialog.close("dismiss");
    }
  };

  const closedByProps: Record<string, string> = {
    closedby: closeOnBackdropClick ? "any" : "closerequest",
  };

  return (
    <dialog
      ref={dialogRef}
      aria-labelledby={titleId}
      aria-describedby={description ? descriptionId : undefined}
      onPointerDown={handleBackdropPointerDown}
      onClick={handleBackdropClick}
      className={[
        "w-[calc(100%-2rem)] rounded-[14px] bg-white border border-[#E2E8F0] p-0 text-[#1E293B] shadow-2xl",
        SIZE_CLASSES[size],
      ].join(" ")}
      {...closedByProps}
    >
      <div className="flex flex-col max-h-[85svh]">
        <div className="flex items-start justify-between gap-4 border-b border-[#E2E8F0] px-6 py-4">
          <div className="min-w-0">
            <h2 id={titleId} className="text-lg font-semibold text-[#0F172A] leading-snug">
              {title}
            </h2>
            {description ? (
              <p id={descriptionId} className="mt-1 text-sm text-[#475569]">
                {description}
              </p>
            ) : null}
          </div>
          <button
            type="button"
            onClick={() => dialogRef.current?.close("close-button")}
            aria-label="Close modal"
            className="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-lg text-[#475569] hover:bg-[#F1F5F9] hover:text-[#0F172A] transition-colors cursor-pointer"
          >
            <X className="h-5 w-5" aria-hidden="true" />
          </button>
        </div>

        <div className="overflow-y-auto px-6 py-5">{children}</div>

        {footer ? (
          <div className="flex flex-wrap items-center justify-end gap-3 border-t border-[#E2E8F0] bg-[#F8FAFC] px-6 py-4 rounded-b-[14px]">
            {footer}
          </div>
        ) : null}
      </div>
    </dialog>
  );
}
