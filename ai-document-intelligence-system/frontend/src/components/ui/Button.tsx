"use client";

import type { ButtonHTMLAttributes, ReactNode } from "react";

export type ButtonVariant = "primary" | "secondary" | "ghost" | "danger" | "outline";
export type ButtonSize = "sm" | "md" | "lg";

export interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: ButtonVariant;
  size?: ButtonSize;
  loading?: boolean;
  leftIcon?: ReactNode;
  rightIcon?: ReactNode;
  fullWidth?: boolean;
}

const VARIANT_CLASSES: Record<ButtonVariant, string> = {
  primary:
    "bg-[#0F4C5C] text-white border border-transparent shadow-xs hover:bg-[#0B3945] focus-visible:outline-[#0F4C5C] disabled:bg-[#94A3B8]",
  secondary:
    "bg-[#E6F4F1] text-[#0F4C5C] border border-[#CBE4DF] hover:bg-[#D5ECE7] focus-visible:outline-[#0F4C5C] disabled:opacity-60",
  outline:
    "bg-white text-[#1E293B] border border-[#E2E8F0] hover:bg-[#F1F5F9] hover:border-[#CBD5E1] focus-visible:outline-[#0F4C5C] disabled:opacity-60",
  ghost:
    "bg-transparent text-[#475569] border border-transparent hover:bg-[#F1F5F9] hover:text-[#1E293B] focus-visible:outline-[#0F4C5C] disabled:opacity-50",
  danger:
    "bg-[#DC2626] text-white border border-transparent shadow-xs hover:bg-[#B91C1C] focus-visible:outline-[#DC2626] disabled:bg-[#FCA5A5]",
};

const SIZE_CLASSES: Record<ButtonSize, string> = {
  sm: "min-h-9 px-3 py-1.5 text-sm rounded-[8px] gap-1.5",
  md: "min-h-11 px-4 py-2 text-sm rounded-[10px] gap-2",
  lg: "min-h-12 px-5 py-2.5 text-base rounded-[10px] gap-2",
};

export function Button({
  variant = "primary",
  size = "md",
  loading = false,
  disabled,
  type = "button",
  leftIcon,
  rightIcon,
  fullWidth = false,
  className = "",
  children,
  ...rest
}: ButtonProps) {
  const isDisabled = Boolean(disabled || loading);

  return (
    <button
      type={type}
      disabled={isDisabled}
      aria-busy={loading || undefined}
      className={[
        "inline-flex items-center justify-center font-medium transition-colors duration-150 cursor-pointer disabled:cursor-not-allowed select-none",
        VARIANT_CLASSES[variant],
        SIZE_CLASSES[size],
        fullWidth ? "w-full" : "",
        className,
      ]
        .filter(Boolean)
        .join(" ")}
      {...rest}
    >
      {loading ? (
        <span
          aria-hidden="true"
          className="inline-block h-4 w-4 rounded-full border-2 border-current border-t-transparent animate-spin"
        />
      ) : (
        leftIcon
      )}
      <span>{children}</span>
      {!loading ? rightIcon : null}
    </button>
  );
}
