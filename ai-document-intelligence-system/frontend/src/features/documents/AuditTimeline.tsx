import { History } from "lucide-react";

import { EmptyState } from "@/components/ui";
import { formatDateTime } from "@/lib/utils/format";
import type { AuditLogResponse } from "@/types/api";

export function AuditTimeline({
  entries,
  emptyTitle = "No audit events recorded yet",
  emptyDescription = "Ingestion events, manual field edits, and reconciliation state transitions appear here.",
}: {
  entries: AuditLogResponse[];
  emptyTitle?: string;
  emptyDescription?: string;
}) {
  if (entries.length === 0) {
    return (
      <EmptyState
        icon={<History className="h-5 w-5" />}
        title={emptyTitle}
        description={emptyDescription}
      />
    );
  }

  return (
    <ol className="space-y-3">
      {entries.map((entry) => {
        const detailEntries = entry.details ? Object.entries(entry.details) : [];
        return (
          <li
            key={entry.id}
            className="rounded-[10px] border border-[#E2E8F0] bg-[#F8FAFC] p-4 space-y-2"
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-2">
                <span className="rounded-md bg-[#E6F4F1] px-2 py-0.5 text-xs font-semibold text-[#0F4C5C]">
                  {entry.action}
                </span>
                <span className="rounded bg-[#F1F5F9] px-2 py-0.5 text-[11px] font-mono text-[#475569]">
                  {entry.stage}
                </span>
                <span className="text-xs font-medium text-[#1E293B]">
                  Actor: <span className="font-mono">{entry.actor}</span>
                </span>
              </div>
              <time className="text-xs text-[#64748B]">{formatDateTime(entry.created_at)}</time>
            </div>

            {detailEntries.length > 0 ? (
              <div className="rounded-lg border border-[#E2E8F0] bg-white p-2.5 text-xs font-mono text-[#334155] overflow-x-auto">
                <pre className="whitespace-pre-wrap break-words">
                  {JSON.stringify(entry.details, null, 2)}
                </pre>
              </div>
            ) : null}
          </li>
        );
      })}
    </ol>
  );
}
