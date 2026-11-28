"use client";

import { AlertCircle, CheckCircle2, Eye, EyeOff, KeyRound } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useState, type FormEvent } from "react";

import { Button, Input } from "@/components/ui";
import { AuthLayoutCard } from "@/features/auth/AuthLayoutCard";
import { authApi } from "@/lib/api/endpoints";
import type { ResetPasswordResponse } from "@/types/api";

const HAS_LETTER_AND_DIGIT = /(?=.*[A-Za-z])(?=.*\d)/;

export function ResetPasswordForm() {
  const searchParams = useSearchParams();
  const initialToken = searchParams.get("token") ?? "";

  const [token, setToken] = useState(initialToken);
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [touched, setTouched] = useState<Record<string, boolean>>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [completed, setCompleted] = useState<ResetPasswordResponse | null>(null);

  const tokenError =
    touched.token && token.trim().length < 8
      ? "Enter the password reset token from your email."
      : undefined;
  const passwordError =
    touched.newPassword && (newPassword.length < 8 || !HAS_LETTER_AND_DIGIT.test(newPassword))
      ? "Use at least 8 characters including a letter and a number."
      : undefined;
  const confirmError =
    touched.confirmPassword && confirmPassword !== newPassword
      ? "Passwords do not match."
      : undefined;

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setTouched({ token: true, newPassword: true, confirmPassword: true });
    setFormError(null);

    if (
      token.trim().length < 8 ||
      newPassword.length < 8 ||
      !HAS_LETTER_AND_DIGIT.test(newPassword) ||
      confirmPassword !== newPassword
    ) {
      return;
    }

    setSubmitting(true);
    try {
      const response = await authApi.resetPassword(token.trim(), newPassword);
      setCompleted(response);
    } catch (error) {
      setFormError(
        error instanceof Error
          ? error.message
          : "Reset token invalid or expired. Request a new reset link."
      );
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <AuthLayoutCard
      title="Set a new password"
      subtitle="Completing a reset invalidates all previously issued active sessions across devices."
      footer={
        <p>
          Need a fresh reset link?{" "}
          <Link href="/forgot-password" className="font-semibold text-[#0F4C5C] hover:underline">
            Request reset token
          </Link>
        </p>
      }
    >
      {completed ? (
        <div className="space-y-4">
          <div
            role="status"
            className="flex items-start gap-2.5 rounded-[10px] border border-[#A7F3D0] bg-[#ECFDF5] p-4 text-sm text-[#065F46]"
          >
            <CheckCircle2 className="mt-0.5 h-5 w-5 shrink-0 text-[#15803D]" aria-hidden="true" />
            <div className="space-y-1">
              <p className="font-semibold">Password updated</p>
              <p>{completed.message}</p>
              <p className="text-xs opacity-90">
                Active sessions revoked: {completed.sessions_revoked}
              </p>
            </div>
          </div>

          <Link
            href="/login?reset=success"
            className="inline-flex min-h-11 w-full items-center justify-center rounded-[10px] bg-[#0F4C5C] px-4 py-2 text-sm font-medium text-white hover:bg-[#0B3945]"
          >
            Sign In with New Password
          </Link>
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
              label="Reset Token"
              name="token"
              type="text"
              autoComplete="one-time-code"
              required
              placeholder="Paste your one-time reset token"
              value={token}
              onChange={(e) => setToken(e.target.value)}
              onBlur={() => setTouched((prev) => ({ ...prev, token: true }))}
              error={tokenError}
            />

            <Input
              label="New Password"
              name="new_password"
              type={showPassword ? "text" : "password"}
              autoComplete="new-password"
              required
              placeholder="At least 8 chars, letter + number"
              value={newPassword}
              onChange={(e) => setNewPassword(e.target.value)}
              onBlur={() => setTouched((prev) => ({ ...prev, newPassword: true }))}
              error={passwordError}
              rightElement={
                <button
                  type="button"
                  aria-pressed={showPassword}
                  aria-label={showPassword ? "Hide password" : "Show password"}
                  onClick={() => setShowPassword((prev) => !prev)}
                  className="inline-flex h-8 w-8 items-center justify-center rounded-md text-[#64748B] hover:bg-[#F1F5F9] hover:text-[#0F172A] cursor-pointer"
                >
                  {showPassword ? (
                    <EyeOff className="h-4 w-4" aria-hidden="true" />
                  ) : (
                    <Eye className="h-4 w-4" aria-hidden="true" />
                  )}
                </button>
              }
            />

            <Input
              label="Confirm New Password"
              name="confirm_password"
              type={showPassword ? "text" : "password"}
              autoComplete="new-password"
              required
              placeholder="Re-enter your new password"
              value={confirmPassword}
              onChange={(e) => setConfirmPassword(e.target.value)}
              onBlur={() => setTouched((prev) => ({ ...prev, confirmPassword: true }))}
              error={confirmError}
            />

            <Button
              type="submit"
              variant="primary"
              size="lg"
              fullWidth
              loading={submitting}
              leftIcon={<KeyRound className="h-4 w-4" aria-hidden="true" />}
            >
              Reset Password
            </Button>
          </form>
        </div>
      )}
    </AuthLayoutCard>
  );
}
