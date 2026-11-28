"use client";

import { RequireRole } from "@/components/auth/RouteGuards";
import { AppShell } from "@/components/layout/AppShell";
import { ReconciliationWorkspace } from "@/features/reconciliation/ReconciliationWorkspace";

export default function ReconciliationPage() {
  return (
    <RequireRole minRole="reviewer">
      <AppShell
        title="Cross-Document Reconciliation"
        description="Audit PDF duplicates and PDF-to-spreadsheet ledger matches by execution run."
      >
        <ReconciliationWorkspace />
      </AppShell>
    </RequireRole>
  );
}
