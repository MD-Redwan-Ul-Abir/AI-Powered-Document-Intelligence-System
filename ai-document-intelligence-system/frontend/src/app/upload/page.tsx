"use client";

import { RequireRole } from "@/components/auth/RouteGuards";
import { AppShell } from "@/components/layout/AppShell";
import { FileUploader } from "@/features/upload/FileUploader";

export default function UploadPage() {
  return (
    <RequireRole minRole="operator">
      <AppShell
        title="Upload Documents"
        description="Submit invoices, scanned PDFs/images, and financial ledgers for automated extraction."
      >
        <FileUploader />
      </AppShell>
    </RequireRole>
  );
}
