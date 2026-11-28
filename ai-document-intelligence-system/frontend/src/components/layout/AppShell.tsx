"use client";

import {
  Activity,
  FileSpreadsheet,
  FileText,
  GitCompareArrows,
  LayoutDashboard,
  LogOut,
  Menu,
  Search,
  Shield,
  UploadCloud,
  Users,
} from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useState, type ComponentType, type ReactNode } from "react";

import { RequireAuth } from "@/components/auth/RouteGuards";
import { BrandLogo, BrandMark } from "@/components/brand/BrandLogo";
import { Button, Drawer, StatusBadge } from "@/components/ui";
import { useAuth } from "@/providers/auth-provider";
import type { UserRole } from "@/types/api";

interface NavItem {
  label: string;
  href: string;
  icon: ComponentType<{ className?: string }>;
  minRole: UserRole;
  matchExact?: boolean;
}

const NAV_ITEMS: NavItem[] = [
  { label: "Overview", href: "/", icon: LayoutDashboard, minRole: "viewer", matchExact: true },
  { label: "Upload Documents", href: "/upload", icon: UploadCloud, minRole: "operator" },
  { label: "Documents", href: "/documents", icon: FileText, minRole: "viewer" },
  { label: "Jobs & Queue", href: "/jobs", icon: Activity, minRole: "viewer" },
  { label: "Extractions", href: "/extractions", icon: FileSpreadsheet, minRole: "viewer" },
  { label: "Reconciliation", href: "/reconciliation", icon: GitCompareArrows, minRole: "reviewer" },
  { label: "Hybrid Search", href: "/search", icon: Search, minRole: "viewer" },
  { label: "User & Role Admin", href: "/admin/users", icon: Users, minRole: "admin" },
];

function isRouteActive(pathname: string, item: NavItem): boolean {
  if (item.matchExact) {
    return pathname === item.href;
  }
  return pathname === item.href || pathname.startsWith(`${item.href}/`);
}

function SidebarNav({
  pathname,
  visibleItems,
  onNavigate,
}: {
  pathname: string;
  visibleItems: NavItem[];
  onNavigate?: () => void;
}) {
  return (
    <nav aria-label="Workspace navigation" className="space-y-1">
      {visibleItems.map((item) => {
        const active = isRouteActive(pathname, item);
        const Icon = item.icon;
        return (
          <Link
            key={item.href}
            href={item.href}
            onClick={onNavigate}
            aria-current={active ? "page" : undefined}
            className={[
              "flex min-h-11 items-center gap-3 rounded-[10px] px-3.5 py-2.5 text-sm font-medium transition-colors",
              active
                ? "bg-[#E6F4F1] text-[#0F4C5C] font-semibold"
                : "text-[#475569] hover:bg-[#F1F5F9] hover:text-[#0F172A]",
            ].join(" ")}
          >
            <Icon
              className={`h-4 w-4 shrink-0 ${active ? "text-[#0F4C5C]" : "text-[#64748B]"}`}
              aria-hidden="true"
            />
            <span>{item.label}</span>
          </Link>
        );
      })}
    </nav>
  );
}

export function AppShell({
  title,
  description,
  actions,
  children,
}: {
  title: string;
  description?: string;
  actions?: ReactNode;
  children: ReactNode;
}) {
  const pathname = usePathname();
  const { user, authMode, hasRole, logout } = useAuth();
  const [mobileNavOpen, setMobileNavOpen] = useState(false);

  const visibleItems = NAV_ITEMS.filter((item) => hasRole(item.minRole));

  return (
    <RequireAuth>
      <div className="min-h-screen flex bg-[#F8FAFC] text-[#1E293B]">
        <a
          href="#main-content"
          className="sr-only focus:not-sr-only focus:fixed focus:top-3 focus:left-3 focus:z-50 focus:rounded-lg focus:bg-[#0F4C5C] focus:px-4 focus:py-2 focus:text-sm focus:font-medium focus:text-white"
        >
          Skip to main content
        </a>

        {/* Desktop Sidebar */}
        <aside className="hidden lg:flex lg:w-68 lg:shrink-0 lg:flex-col lg:border-r lg:border-[#E2E8F0] lg:bg-white">
          <div className="flex h-16 items-center border-b border-[#E2E8F0] px-5">
            <Link
              href="/"
              className="min-w-0 rounded-lg focus-visible:outline-2 focus-visible:outline-[#0F4C5C]"
              aria-label="DocIntel Financial Overview"
            >
              <BrandLogo size="md" />
            </Link>
          </div>

          <div className="flex-1 overflow-y-auto px-3 py-4">
            <SidebarNav pathname={pathname} visibleItems={visibleItems} />
          </div>

          <div className="border-t border-[#E2E8F0] p-4 space-y-3 bg-[#F8FAFC]">
            <div className="space-y-1">
              <div className="flex items-center justify-between gap-2">
                <p className="text-sm font-semibold text-[#0F172A] truncate">
                  {user?.full_name || user?.email || user?.subject || "Workspace User"}
                </p>
                {user?.role ? <StatusBadge status={user.role} /> : null}
              </div>
              {user?.email ? (
                <p className="text-xs text-[#64748B] truncate">{user.email}</p>
              ) : null}
              {user?.registration_id ? (
                <p className="text-[11px] font-mono text-[#64748B] truncate">
                  ID: {user.registration_id}
                </p>
              ) : null}
            </div>

            {authMode !== "disabled" ? (
              <Button
                variant="outline"
                size="sm"
                fullWidth
                leftIcon={<LogOut className="h-4 w-4" aria-hidden="true" />}
                onClick={() => void logout()}
              >
                Sign Out
              </Button>
            ) : (
              <div className="flex items-center gap-2 rounded-lg border border-[#BFDBFE] bg-[#EFF6FF] px-3 py-2 text-xs text-[#1E40AF]">
                <Shield className="h-4 w-4 shrink-0" aria-hidden="true" />
                <span>Dev Mode (Auth Disabled)</span>
              </div>
            )}
          </div>
        </aside>

        {/* Main Column */}
        <div className="flex min-w-0 flex-1 flex-col">
          <header className="sticky top-0 z-20 flex min-h-16 items-center justify-between gap-3 border-b border-[#E2E8F0] bg-white/95 px-4 py-3 backdrop-blur-xs sm:px-6 lg:px-8">
            <div className="flex min-w-0 items-center gap-3">
              <button
                type="button"
                onClick={() => setMobileNavOpen(true)}
                aria-label="Open navigation menu"
                className="inline-flex h-10 w-10 items-center justify-center rounded-[10px] border border-[#E2E8F0] text-[#1E293B] hover:bg-[#F1F5F9] lg:hidden cursor-pointer"
              >
                <Menu className="h-5 w-5" aria-hidden="true" />
              </button>
              <Link
                href="/"
                aria-label="DocIntel Financial home"
                className="lg:hidden shrink-0"
              >
                <BrandMark size="sm" />
              </Link>
              <div className="min-w-0">
                <h1 className="text-lg font-bold tracking-tight text-[#0F172A] sm:text-xl truncate">
                  {title}
                </h1>
                {description ? (
                  <p className="hidden sm:block text-xs text-[#475569] truncate">{description}</p>
                ) : null}
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-2.5">
              {actions}
              {user?.role ? (
                <span className="hidden sm:inline-flex">
                  <StatusBadge status={user.role} />
                </span>
              ) : null}
            </div>
          </header>

          {authMode === "disabled" ? (
            <div className="border-b border-[#FDE68A] bg-[#FFFBEB] px-4 py-2 text-xs text-[#92400E] sm:px-6 lg:px-8">
              Backend authentication is currently disabled (<code className="font-mono">AUTH_ENABLED=false</code>). Requests run under the configured development subject.
            </div>
          ) : null}

          <main
            id="main-content"
            className="mx-auto w-full max-w-[1440px] flex-1 px-4 py-6 sm:px-6 lg:px-8"
          >
            {children}
          </main>
        </div>

        {/* Mobile Drawer Navigation */}
        <Drawer
          open={mobileNavOpen}
          onClose={() => setMobileNavOpen(false)}
          title="DocIntel Financial"
          description="Navigate financial document workflows"
          side="left"
          widthClassName="w-[min(86vw,20rem)]"
          footer={
            authMode !== "disabled" ? (
              <Button
                variant="outline"
                size="sm"
                fullWidth
                leftIcon={<LogOut className="h-4 w-4" aria-hidden="true" />}
                onClick={() => {
                  setMobileNavOpen(false);
                  void logout();
                }}
              >
                Sign Out
              </Button>
            ) : undefined
          }
        >
          <div className="space-y-4">
            <div className="pb-3 border-b border-[#E2E8F0]">
              <BrandLogo size="sm" />
            </div>
            <SidebarNav
              pathname={pathname}
              visibleItems={visibleItems}
              onNavigate={() => setMobileNavOpen(false)}
            />
            {user ? (
              <div className="rounded-[10px] border border-[#E2E8F0] bg-[#F8FAFC] p-3 text-xs text-[#475569] space-y-1">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-semibold text-[#0F172A] truncate">
                    {user.full_name || user.email || user.subject}
                  </span>
                  <StatusBadge status={user.role} />
                </div>
                {user.email ? <p className="truncate">{user.email}</p> : null}
              </div>
            ) : null}
          </div>
        </Drawer>
      </div>
    </RequireAuth>
  );
}
