"use client";

import { RequireRole } from "@/components/auth/RouteGuards";
import { AppShell } from "@/components/layout/AppShell";
import { AdminUsersConsole } from "@/features/admin/AdminUsersConsole";

export default function AdminUsersPage() {
  return (
    <RequireRole minRole="admin">
      <AppShell
        title="User & Role Governance"
        description="Manage RBAC roles, account status, and immutable security audit trails."
      >
        <AdminUsersConsole />
      </AppShell>
    </RequireRole>
  );
}
