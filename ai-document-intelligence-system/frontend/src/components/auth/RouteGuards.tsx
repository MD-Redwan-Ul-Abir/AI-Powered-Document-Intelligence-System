"use client";

import { ArrowLeft, ShieldAlert } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, type ReactNode } from "react";

import { Card } from "@/components/ui/Card";
import { Skeleton } from "@/components/ui/Skeleton";
import { useAuth } from "@/providers/auth-provider";
import type { UserRole } from "@/types/api";

export function RequireAuth({ children }: { children: ReactNode }) {
  const { status, authMode, isAuthenticated } = useAuth();
  const router = useRouter();
  const pathname = usePathname();

  useEffect(() => {
    if (status === "unauthenticated" && authMode !== "disabled") {
      const qs = typeof window !== "undefined" ? window.location.search : "";
      const target = qs ? `${pathname}${qs}` : pathname;
      router.replace(`/login?next=${encodeURIComponent(target || "/")}`);
    }
  }, [authMode, pathname, router, status]);

  if (status === "loading") {
    return (
      <div className="space-y-4 p-6" aria-label="Loading workspace">
        <Skeleton className="h-8 w-56" />
        <Skeleton className="h-28 w-full" />
        <Skeleton className="h-64 w-full" />
      </div>
    );
  }

  if (!isAuthenticated && authMode !== "disabled") {
    return (
      <div className="flex min-h-[50vh] items-center justify-center p-6">
        <p className="text-sm text-[#475569]">Redirecting to sign in...</p>
      </div>
    );
  }

  return <>{children}</>;
}

export function RequireRole({
  minRole,
  children,
}: {
  minRole: UserRole;
  children: ReactNode;
}) {
  const { user, hasRole, status } = useAuth();

  return (
    <RequireAuth>
      {status === "authenticated" && !hasRole(minRole) ? (
        <div className="mx-auto max-w-xl py-10">
          <Card className="p-8 text-center">
            <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-full bg-[#FEF2F2] text-[#DC2626]">
              <ShieldAlert className="h-6 w-6" aria-hidden="true" />
            </div>
            <h1 className="mt-4 text-xl font-semibold text-[#0F172A]">
              Restricted Access ({minRole} role required)
            </h1>
            <p className="mt-2 text-sm text-[#475569] leading-relaxed">
              Your account is signed in with the{" "}
              <span className="font-semibold text-[#1E293B]">{user?.role ?? "viewer"}</span> role.
              This workspace requires at least{" "}
              <span className="font-semibold text-[#1E293B]">{minRole}</span> permissions.
            </p>
            <div className="mt-6 flex justify-center">
              <Link
                href="/"
                className="inline-flex min-h-11 items-center gap-2 rounded-[10px] bg-[#0F4C5C] px-4 py-2 text-sm font-medium text-white hover:bg-[#0B3945] transition-colors"
              >
                <ArrowLeft className="h-4 w-4" aria-hidden="true" />
                Back to Overview
              </Link>
            </div>
          </Card>
        </div>
      ) : (
        <>{children}</>
      )}
    </RequireAuth>
  );
}
