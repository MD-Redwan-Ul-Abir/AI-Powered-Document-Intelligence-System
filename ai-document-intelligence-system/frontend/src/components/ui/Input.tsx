"use client";

import {
  forwardRef,
  useId,
  type InputHTMLAttributes,
  type ReactNode,
  type TextareaHTMLAttributes,
} from "react";

export interface InputProps extends InputHTMLAttributes<HTMLInputElement> {
  label: string;
  hint?: string;
  error?: string;
  rightElement?: ReactNode;
  containerClassName?: string;
}

export const Input = forwardRef<HTMLInputElement, InputProps>(function Input(
  {
    label,
    hint,
    error,
    rightElement,
    containerClassName = "",
    className = "",
    id,
    required,
    ...rest
  },
  ref
) {
  const generatedId = useId();
  const inputId = id ?? generatedId;
  const hintId = `${inputId}-hint`;
  const errorId = `${inputId}-error`;
  const describedBy = [hint ? hintId : null, error ? errorId : null].filter(Boolean).join(" ");

  return (
    <div className={`space-y-1.5 ${containerClassName}`}>
      <label htmlFor={inputId} className="block text-sm font-medium text-[#1E293B]">
        {label}
        {required ? (
          <span className="ml-1 text-[#DC2626]" aria-hidden="true">
            *
          </span>
        ) : null}
      </label>

      <div className="relative">
        <input
          ref={ref}
          id={inputId}
          required={required}
          aria-invalid={error ? "true" : "false"}
          aria-describedby={describedBy || undefined}
          className={[
            "field-control block w-full min-h-11 rounded-[10px] border bg-white px-3.5 py-2 text-sm text-[#0F172A] placeholder:text-[#94A3B8] transition-colors focus:outline-none focus:ring-2",
            error
              ? "border-[#DC2626] focus:border-[#DC2626] focus:ring-[#DC2626]/20"
              : "border-[#CBD5E1] hover:border-[#94A3B8] focus:border-[#0F4C5C] focus:ring-[#0F4C5C]/20",
            rightElement ? "pr-11" : "",
            "disabled:bg-[#F1F5F9] disabled:text-[#64748B] disabled:cursor-not-allowed",
            className,
          ]
            .filter(Boolean)
            .join(" ")}
          {...rest}
        />
        {rightElement ? (
          <div className="absolute inset-y-0 right-1.5 flex items-center">{rightElement}</div>
        ) : null}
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

export interface TextareaProps extends TextareaHTMLAttributes<HTMLTextAreaElement> {
  label: string;
  hint?: string;
  error?: string;
  containerClassName?: string;
}

export const Textarea = forwardRef<HTMLTextAreaElement, TextareaProps>(function Textarea(
  { label, hint, error, containerClassName = "", className = "", id, required, ...rest },
  ref
) {
  const generatedId = useId();
  const fieldId = id ?? generatedId;
  const hintId = `${fieldId}-hint`;
  const errorId = `${fieldId}-error`;
  const describedBy = [hint ? hintId : null, error ? errorId : null].filter(Boolean).join(" ");

  return (
    <div className={`space-y-1.5 ${containerClassName}`}>
      <label htmlFor={fieldId} className="block text-sm font-medium text-[#1E293B]">
        {label}
        {required ? (
          <span className="ml-1 text-[#DC2626]" aria-hidden="true">
            *
          </span>
        ) : null}
      </label>

      <textarea
        ref={ref}
        id={fieldId}
        required={required}
        aria-invalid={error ? "true" : "false"}
        aria-describedby={describedBy || undefined}
        className={[
          "field-control block w-full rounded-[10px] border bg-white px-3.5 py-2.5 text-sm text-[#0F172A] placeholder:text-[#94A3B8] transition-colors focus:outline-none focus:ring-2",
          error
            ? "border-[#DC2626] focus:border-[#DC2626] focus:ring-[#DC2626]/20"
            : "border-[#CBD5E1] hover:border-[#94A3B8] focus:border-[#0F4C5C] focus:ring-[#0F4C5C]/20",
          "disabled:bg-[#F1F5F9] disabled:text-[#64748B] disabled:cursor-not-allowed",
          className,
        ]
          .filter(Boolean)
          .join(" ")}
        {...rest}
      />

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
