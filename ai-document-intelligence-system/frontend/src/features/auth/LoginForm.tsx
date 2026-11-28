"use client";

import { AlertCircle, CheckCircle2, Eye, EyeOff, LogIn } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useState, type FormEvent } from "react";

import { Button, Input } from "@/components/ui";
import { AuthLayoutCard } from "@/features/auth/AuthLayoutCard";
import { useAuth } from "@/providers/auth-provider";
import { useToast } from "@/providers/toast-provider";

function safeNextPath(raw: string | null): string {
  if (!raw) return "/";
  if (!raw.startsWith("/") || raw.startsWith("//")) return "/";
  return raw;
}

export function LoginForm() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const { login } = useAuth();
  const toast = useToast();

  const nextUrl = safeNextPath(searchParams.get("next"));
  const reason = searchParams.get("reason");
  const resetDone = searchParams.get("reset") === "success";

  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [touched, setTouched] = useState<{ email?: boolean; password?: boolean }>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const emailError =
    touched.email && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email.trim())
      ? "Enter a valid work email address."
      : undefined;
  const passwordError =
    touched.password && password.length === 0 ? "Password is required." : undefined;

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setTouched({ email: true, password: true });
    setFormError(null);

    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email.trim()) || !password) {
      return;
    }

    setSubmitting(true);
    try {
      const signedInUser = await login({ email: email.trim(), password });
      toast.success(
        `Welcome back, ${signedInUser.full_name || signedInUser.email || "Operator"}`,
        `Signed in with ${signedInUser.role} permissions.`
      );
      router.replace(nextUrl);
    } catch (error) {
      const message =
        error instanceof Error ? error.message : "Unable to sign in. Please check credentials.";
      setFormError(message);
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <AuthLayoutCard
      title="Sign in to DocIntel"
      subtitle="Access financial document uploads, extraction validation, and cross-document audits."
      footer={
        <p>
          Need an operator account?{" "}
          <Link href="/register" className="font-semibold text-[#0F4C5C] hover:underline">
            Create an account
          </Link>
        </p>
      }
    >
      <div className="space-y-4">
        {reason === "TOKEN_EXPIRED" || reason === "TOKEN_REVOKED" || reason === "TOKEN_INVALID" ? (
          <div
            role="status"
            className="flex items-start gap-2.5 rounded-[10px] border border-[#FDE68A] bg-[#FFFBEB] p-3.5 text-sm text-[#92400E]"
          >
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-[#D97706]" aria-hidden="true" />
            <span>
              Your previous session ended ({reason.toLowerCase().replace(/_/g, " ")}). Sign in again
              to continue.
            </span>
          </div>
        ) : null}

        {resetDone ? (
          <div
            role="status"
            className="flex items-start gap-2.5 rounded-[10px] border border-[#A7F3D0] bg-[#ECFDF5] p-3.5 text-sm text-[#065F46]"
          >
            <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-[#15803D]" aria-hidden="true" />
            <span>Password reset complete. Sign in with your new password.</span>
          </div>
        ) : null}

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
            label="Work Email"
            name="email"
            type="email"
            autoComplete="username"
            required
            placeholder="finance@company.com"
            value={email}
            onChange={(e) => {
              setEmail(e.target.value);
              if (formError) setFormError(null);
            }}
            onBlur={() => setTouched((prev) => ({ ...prev, email: true }))}
            error={emailError}
          />

          <div className="space-y-1.5">
            <Input
              label="Password"
              name="password"
              type={showPassword ? "text" : "password"}
              autoComplete="current-password"
              required
              placeholder="Enter your password"
              value={password}
              onChange={(e) => {
                setPassword(e.target.value);
                if (formError) setFormError(null);
              }}
              onBlur={() => setTouched((prev) => ({ ...prev, password: true }))}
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
            <div className="flex justify-end">
              <Link
                href="/forgot-password"
                className="text-xs font-medium text-[#0F4C5C] hover:underline"
              >
                Forgot password?
              </Link>
            </div>
          </div>

          <Button
            type="submit"
            variant="primary"
            size="lg"
            fullWidth
            loading={submitting}
            leftIcon={<LogIn className="h-4 w-4" aria-hidden="true" />}
          >
            Sign In
          </Button>
        </form>
      </div>
    </AuthLayoutCard>
  );
}
