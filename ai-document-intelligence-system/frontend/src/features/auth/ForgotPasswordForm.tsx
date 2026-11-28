"use client";

import { AlertCircle, ArrowRight, CheckCircle2, Mail } from "lucide-react";
import Link from "next/link";
import { useState, type FormEvent } from "react";

import { Button, Input } from "@/components/ui";
import { AuthLayoutCard } from "@/features/auth/AuthLayoutCard";
import { authApi } from "@/lib/api/endpoints";
import type { ForgotPasswordResponse } from "@/types/api";

export function ForgotPasswordForm() {
  const [email, setEmail] = useState("");
  const [touched, setTouched] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [result, setResult] = useState<ForgotPasswordResponse | null>(null);

  const emailError =
    touched && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email.trim())
      ? "Enter a valid email address."
      : undefined;

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setTouched(true);
    setFormError(null);

    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email.trim())) {
      return;
    }

    setSubmitting(true);
    try {
      const response = await authApi.forgotPassword(email.trim());
      setResult(response);
    } catch (error) {
      setFormError(
        error instanceof Error ? error.message : "Unable to process password reset request."
      );
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <AuthLayoutCard
      title="Reset your password"
      subtitle="Enter your account email. If an active account matches, instructions will be issued."
      footer={
        <p>
          Remembered your password?{" "}
          <Link href="/login" className="font-semibold text-[#0F4C5C] hover:underline">
            Back to sign in
          </Link>
        </p>
      }
    >
      {result ? (
        <div className="space-y-4">
          <div
            role="status"
            className="flex items-start gap-2.5 rounded-[10px] border border-[#A7F3D0] bg-[#ECFDF5] p-4 text-sm text-[#065F46]"
          >
            <CheckCircle2 className="mt-0.5 h-5 w-5 shrink-0 text-[#15803D]" aria-hidden="true" />
            <div className="space-y-1">
              <p className="font-semibold">Reset request accepted</p>
              <p>{result.message}</p>
              <p className="text-xs opacity-90">
                Tokens remain valid for {result.expires_in_minutes} minutes and expire immediately after use.
              </p>
            </div>
          </div>

          {result.debug_reset_token ? (
            <div className="rounded-[10px] border border-[#BFDBFE] bg-[#EFF6FF] p-4 text-xs text-[#1E40AF] space-y-2">
              <p className="font-semibold">Development Mode Reset Token</p>
              <code className="block break-all rounded bg-white/80 p-2 font-mono text-[11px] text-[#0F172A]">
                {result.debug_reset_token}
              </code>
              <Link
                href={`/reset-password?token=${encodeURIComponent(result.debug_reset_token)}`}
                className="inline-flex items-center gap-1.5 font-semibold text-[#0F4C5C] hover:underline"
              >
                Continue to Reset Password
                <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
              </Link>
            </div>
          ) : null}

          <div className="pt-2">
            <Link
              href="/reset-password"
              className="inline-flex min-h-11 w-full items-center justify-center rounded-[10px] border border-[#E2E8F0] bg-white px-4 py-2 text-sm font-medium text-[#1E293B] hover:bg-[#F1F5F9]"
            >
              I already have a reset token
            </Link>
          </div>
        </div>
      ) : (
        <div className="space-y-4">
          {formError ? (
            <div
              role="alert"
              className="flex items-start gap-2.5 rounded-[10px] border border-[#FECACA] bg-[#FEF2F2] p-3.5 text-sm text-[#991B1B]"
            >
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-[#DC2626]" aria-hidden="true" />
              <span>{formError}</span>
            </div>
          ) : null}

          <form onSubmit={(e) => void handleSubmit(e)} noValidate className="space-y-4">
            <Input
              label="Account Email"
              name="email"
              type="email"
              autoComplete="email"
              required
              placeholder="finance@company.com"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              onBlur={() => setTouched(true)}
              error={emailError}
            />

            <Button
              type="submit"
              variant="primary"
              size="lg"
              fullWidth
              loading={submitting}
              leftIcon={<Mail className="h-4 w-4" aria-hidden="true" />}
            >
              Send Reset Instructions
            </Button>
          </form>
        </div>
      )}
    </AuthLayoutCard>
  );
}
