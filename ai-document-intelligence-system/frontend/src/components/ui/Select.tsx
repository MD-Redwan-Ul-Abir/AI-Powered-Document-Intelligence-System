"use client";

import { ChevronDown } from "lucide-react";
import { forwardRef, useId, type SelectHTMLAttributes } from "react";

export interface SelectOption {
  value: string;
  label: string;
  disabled?: boolean;
}

export interface SelectProps extends SelectHTMLAttributes<HTMLSelectElement> {
  label: string;
  options: SelectOption[];
  placeholder?: string;
  hint?: string;
  error?: string;
  containerClassName?: string;
}

export const Select = forwardRef<HTMLSelectElement, SelectProps>(function Select(
  {
    label,
    options,
    placeholder,
    hint,
    error,
    containerClassName = "",
    className = "",
    id,
    required,
    ...rest
  },
  ref
) {
  const generatedId = useId();
  const selectId = id ?? generatedId;
  const hintId = `${selectId}-hint`;
  const errorId = `${selectId}-error`;
  const describedBy = [hint ? hintId : null, error ? errorId : null].filter(Boolean).join(" ");

  return (
    <div className={`space-y-1.5 ${containerClassName}`}>
      <label htmlFor={selectId} className="block text-sm font-medium text-[#1E293B]">
        {label}
        {required ? (
          <span className="ml-1 text-[#DC2626]" aria-hidden="true">
            *
          </span>
        ) : null}
      </label>

      <div className="relative">
        <select
          ref={ref}
          id={selectId}
          required={required}
          aria-invalid={error ? "true" : "false"}
          aria-describedby={describedBy || undefined}
          className={[
            "field-control block w-full min-h-11 appearance-none rounded-[10px] border bg-white pl-3.5 pr-10 py-2 text-sm text-[#0F172A] transition-colors focus:outline-none focus:ring-2",
            error
              ? "border-[#DC2626] focus:border-[#DC2626] focus:ring-[#DC2626]/20"
              : "border-[#CBD5E1] hover:border-[#94A3B8] focus:border-[#0F4C5C] focus:ring-[#0F4C5C]/20",
            "disabled:bg-[#F1F5F9] disabled:text-[#64748B] disabled:cursor-not-allowed",
            className,
          ]
            .filter(Boolean)
            .join(" ")}
          {...rest}
        >
          {placeholder ? <option value="">{placeholder}</option> : null}
          {options.map((opt) => (
            <option key={opt.value} value={opt.value} disabled={opt.disabled}>
              {opt.label}
            </option>
          ))}
        </select>
        <ChevronDown
          aria-hidden="true"
          className="pointer-events-none absolute right-3 top-1/2 h-4 w-4 -translate-y-1/2 text-[#64748B]"
        />
      </div>

      {hint && !error ? (
        <p id={hintId} className="text-xs text-[#64748B]">
          {hint}
        </p>
      ) : null}

      {error ? (
        <p id={errorId} role="alert" className="text-xs font-medium text-[#DC2626]">
          {error}
        </p>
      ) : null}
    </div>
  );
});
