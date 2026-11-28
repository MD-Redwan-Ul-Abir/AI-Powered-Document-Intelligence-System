import { AppShell } from "@/components/layout/AppShell";
import { JobsConsole } from "@/features/documents/JobsConsole";

export default function JobsPage() {
  return (
    <AppShell
      title="Processing Jobs & Queues"
      description="Track asynchronous Celery ingestion queues, retry counts, and worker errors."
    >
      <JobsConsole />
    </AppShell>
  );
}
