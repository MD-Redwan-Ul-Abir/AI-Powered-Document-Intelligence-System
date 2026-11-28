"use client";

import { X } from "lucide-react";
import { useEffect, useId, useRef, type PointerEvent as ReactPointerEvent, type ReactNode } from "react";

export interface DrawerProps {
  open: boolean;
  onClose: () => void;
  title: string;
  description?: string;
  side?: "left" | "right";
  widthClassName?: string;
  children: ReactNode;
  footer?: ReactNode;
}

export function Drawer({
  open,
  onClose,
  title,
  description,
  side = "right",
  widthClassName = "w-[min(92vw,30rem)]",
  children,
  footer,
}: DrawerProps) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const pointerStartedOnBackdropRef = useRef(false);
  const titleId = useId();
  const descriptionId = useId();

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;

    if (open && !dialog.open) {
      dialog.showModal();
    } else if (!open && dialog.open) {
      dialog.close();
    }
  }, [open]);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;

    const handleClose = () => {
      dialog.returnValue = "";
      onClose();
    };

    dialog.addEventListener("close", handleClose);
    return () => dialog.removeEventListener("close", handleClose);
  }, [onClose]);

  const handlePointerDown = (event: ReactPointerEvent<HTMLDialogElement>) => {
    pointerStartedOnBackdropRef.current = event.target === dialogRef.current;
  };

  const handleClick = (event: React.MouseEvent<HTMLDialogElement>) => {
    const dialog = dialogRef.current;
    if (!dialog || !pointerStartedOnBackdropRef.current) {
      pointerStartedOnBackdropRef.current = false;
      return;
    }
    pointerStartedOnBackdropRef.current = false;
    if (event.target === dialog) {
      dialog.close("dismiss");
    }
  };

  const closedByProps: Record<string, string> = {
    closedby: "any",
  };

  return (
    <dialog
      ref={dialogRef}
      aria-labelledby={titleId}
      aria-describedby={description ? descriptionId : undefined}
      onPointerDown={handlePointerDown}
      onClick={handleClick}
      className={[
        "drawer-dialog bg-white p-0 text-[#1E293B] shadow-2xl border-[#E2E8F0]",
        side === "left" ? "drawer-left border-r" : "border-l",
        widthClassName,
      ].join(" ")}
      {...closedByProps}
    >
      <div className="flex h-[100svh] flex-col">
        <div className="flex items-start justify-between gap-3 border-b border-[#E2E8F0] px-5 py-4">
          <div className="min-w-0">
            <h2 id={titleId} className="text-base font-semibold text-[#0F172A] leading-snug">
              {title}
            </h2>
            {description ? (
              <p id={descriptionId} className="mt-1 text-xs text-[#475569]">
                {description}
              </p>
            ) : null}
          </div>
          <button
            type="button"
            onClick={() => dialogRef.current?.close("close-button")}
            aria-label="Close panel"
            className="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-lg text-[#475569] hover:bg-[#F1F5F9] hover:text-[#0F172A] transition-colors cursor-pointer"
          >
            <X className="h-5 w-5" aria-hidden="true" />
          </button>
        </div>

        <div className="flex-1 overflow-y-auto px-5 py-4">{children}</div>

        {footer ? (
          <div className="flex flex-wrap items-center justify-end gap-2.5 border-t border-[#E2E8F0] bg-[#F8FAFC] px-5 py-3.5">
            {footer}
          </div>
        ) : null}
      </div>
    </dialog>
  );
}
