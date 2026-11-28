import { LockKeyhole } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";

import { BrandLogo } from "@/components/brand/BrandLogo";
import { Card } from "@/components/ui";

export function AuthLayoutCard({
  badge = "Verified Financial Ingestion Workspace",
  title,
  subtitle,
  children,
  footer,
}: {
  badge?: string;
  title: string;
  subtitle: string;
  children: ReactNode;
  footer?: ReactNode;
}) {
  return (
    <div className="min-h-screen flex flex-col justify-center bg-gradient-to-b from-[#F8FAFC] via-[#F8FAFC] to-[#E6F4F1]/40 px-4 py-10 sm:px-6">
      <div className="mx-auto w-full max-w-md space-y-6">
        <div className="text-center space-y-3">
          <div className="flex justify-center">
            <Link
              href="/"
              className="rounded-xl p-1 transition-opacity hover:opacity-90 focus-visible:outline-2 focus-visible:outline-[#0F4C5C]"
              aria-label="DocIntel Financial Home"
            >
              <BrandLogo size="lg" centered />
            </Link>
          </div>
          <div className="flex justify-center">
            <span className="inline-flex items-center rounded-full border border-[#B2DDD5] bg-[#E6F4F1] px-3 py-1 text-xs font-semibold text-[#0F4C5C]">
              {badge}
            </span>
          </div>
          <h1 className="text-2xl font-bold tracking-tight text-[#0F172A]">{title}</h1>
          <p className="text-sm text-[#475569] leading-relaxed">{subtitle}</p>
        </div>

        <Card className="p-6 sm:p-8 shadow-sm">
          {children}
          {footer ? (
            <div className="mt-6 border-t border-[#E2E8F0] pt-5 text-center text-sm text-[#475569]">
              {footer}
            </div>
          ) : null}
        </Card>

        <p className="flex items-center justify-center gap-1.5 text-xs text-[#64748B]">
          <LockKeyhole className="h-3.5 w-3.5 text-[#0F4C5C]" aria-hidden="true" />
          <span>Access tokens remain strictly in memory; sessions rotate securely.</span>
        </p>
      </div>
    </div>
  );
}
