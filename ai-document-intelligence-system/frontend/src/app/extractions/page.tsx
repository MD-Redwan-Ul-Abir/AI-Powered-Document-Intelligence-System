import { AppShell } from "@/components/layout/AppShell";
import { ExtractionsConsole } from "@/features/extractions/ExtractionsConsole";

export default function ExtractionsPage() {
  return (
    <AppShell
      title="Extracted Invoices & Ledgers"
      description="Filter, review, correct, and export structured financial extractions."
    >
      <ExtractionsConsole />
    </AppShell>
  );
}
