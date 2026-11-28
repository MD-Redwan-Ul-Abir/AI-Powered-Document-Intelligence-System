"use client";

import { AlertCircle, Eye, EyeOff, UserPlus } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";

import { Button, Input } from "@/components/ui";
import { AuthLayoutCard } from "@/features/auth/AuthLayoutCard";
import { useAuth } from "@/providers/auth-provider";
import { useToast } from "@/providers/toast-provider";

const PHONE_REGEX = /^\+?\d{7,15}$/;
const HAS_LETTER_AND_DIGIT = /(?=.*[A-Za-z])(?=.*\d)/;

export function RegisterForm() {
  const router = useRouter();
  const { register } = useAuth();
  const toast = useToast();

  const [fullName, setFullName] = useState("");
  const [email, setEmail] = useState("");
  const [phoneNumber, setPhoneNumber] = useState("");
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [touched, setTouched] = useState<Record<string, boolean>>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const normalizedPhone = phoneNumber.replace(/[\s\-()]/g, "");

  const errors = {
    fullName:
      touched.fullName && fullName.trim().length < 2
        ? "Enter your full name (at least 2 characters)."
        : undefined,
    email:
      touched.email && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email.trim())
        ? "Enter a valid email address."
        : undefined,
    phoneNumber:
      touched.phoneNumber && !PHONE_REGEX.test(normalizedPhone)
        ? "Enter 7 to 15 digits (optional leading +)."
        : undefined,
    password:
      touched.password && (password.length < 8 || !HAS_LETTER_AND_DIGIT.test(password))
        ? "Use at least 8 characters including a letter and a number."
        : undefined,
    confirmPassword:
      touched.confirmPassword && confirmPassword !== password
        ? "Passwords do not match."
        : undefined,
  };

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setTouched({
      fullName: true,
      email: true,
      phoneNumber: true,
      password: true,
      confirmPassword: true,
    });
    setFormError(null);

    if (
      fullName.trim().length < 2 ||
      !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email.trim()) ||
      !PHONE_REGEX.test(normalizedPhone) ||
      password.length < 8 ||
      !HAS_LETTER_AND_DIGIT.test(password) ||
      confirmPassword !== password
    ) {
      return;
    }

    setSubmitting(true);
    try {
      const created = await register({
        full_name: fullName.trim(),
        email: email.trim(),
        phone_number: normalizedPhone,
        password,
      });
      toast.success(
        "Account created",
        created.registration_id
          ? `Registration ID ${created.registration_id} assigned (${created.role} role).`
          : `Signed in as ${created.email}.`
      );
      router.replace("/");
    } catch (error) {
      setFormError(
        error instanceof Error ? error.message : "Registration failed. Review your details."
      );
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <AuthLayoutCard
      title="Create an Operator Account"
      subtitle="Register with your name, email, and phone number to receive a verified Registration ID."
      footer={
        <p>
          Already registered?{" "}
          <Link href="/login" className="font-semibold text-[#0F4C5C] hover:underline">
            Sign in
          </Link>
        </p>
      }
    >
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
            label="Full Name"
            name="full_name"
            type="text"
            autoComplete="name"
            required
            placeholder="Alex Rivera"
            value={fullName}
            onChange={(e) => setFullName(e.target.value)}
            onBlur={() => setTouched((prev) => ({ ...prev, fullName: true }))}
            error={errors.fullName}
          />

          <Input
            label="Work Email"
            name="email"
            type="email"
            autoComplete="email"
            required
            placeholder="alex@company.com"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            onBlur={() => setTouched((prev) => ({ ...prev, email: true }))}
            error={errors.email}
          />

          <Input
            label="Phone Number"
            name="phone_number"
            type="tel"
            autoComplete="tel"
            required
            placeholder="+15551234567"
            hint="7 to 15 digits with optional leading + country code."
            value={phoneNumber}
            onChange={(e) => setPhoneNumber(e.target.value)}
            onBlur={() => setTouched((prev) => ({ ...prev, phoneNumber: true }))}
            error={errors.phoneNumber}
          />

          <Input
            label="Password"
            name="password"
            type={showPassword ? "text" : "password"}
            autoComplete="new-password"
            required
            placeholder="At least 8 chars, letter + number"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            onBlur={() => setTouched((prev) => ({ ...prev, password: true }))}
            error={errors.password}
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
            label="Confirm Password"
            name="confirm_password"
            type={showPassword ? "text" : "password"}
            autoComplete="new-password"
            required
            placeholder="Re-enter your password"
            value={confirmPassword}
            onChange={(e) => setConfirmPassword(e.target.value)}
            onBlur={() => setTouched((prev) => ({ ...prev, confirmPassword: true }))}
            error={errors.confirmPassword}
          />

          <Button
            type="submit"
            variant="primary"
            size="lg"
            fullWidth
            loading={submitting}
            leftIcon={<UserPlus className="h-4 w-4" aria-hidden="true" />}
          >
            Create Account
          </Button>
        </form>
      </div>
    </AuthLayoutCard>
  );
}
