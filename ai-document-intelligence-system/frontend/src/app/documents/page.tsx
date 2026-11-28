import { AppShell } from "@/components/layout/AppShell";
import { DocumentsConsole } from "@/features/documents/DocumentsConsole";

export default function DocumentsPage() {
  return (
    <AppShell
      title="Documents"
      description="Inspect uploaded financial files, monitor extraction statuses, or trigger reprocessing."
    >
      <DocumentsConsole />
    </AppShell>
  );
}
