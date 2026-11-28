"use client";

import { RotateCw } from "lucide-react";
import Link from "next/link";

import {
  Button,
  EmptyState,
  ResponsiveTable,
  StatusBadge,
  type TableColumn,
} from "@/components/ui";
import { formatDateTime, truncateId } from "@/lib/utils/format";
import type { JobStatusResponse } from "@/types/api";

export function ProcessingTable({
  jobs,
  loading = false,
  canReprocess = false,
  reprocessingJobId = null,
  onReprocess,
}: {
  jobs: JobStatusResponse[];
  loading?: boolean;
  canReprocess?: boolean;
  reprocessingJobId?: string | null;
  onReprocess?: (jobId: string) => void;
}) {
  const columns: Array<TableColumn<JobStatusResponse>> = [
    {
      key: "job_id",
      label: "Job ID",
      render: (row) => (
        <span className="font-mono text-xs text-[#334155]" title={row.id}>
          {truncateId(row.id, 12)}
        </span>
      ),
    },
    {
      key: "document",
      label: "Document",
      render: (row) => (
        <Link
          href={`/documents/${row.document_id}`}
          className="font-mono text-xs font-medium text-[#0F4C5C] hover:underline"
        >
          {truncateId(row.document_id, 12)}
        </Link>
      ),
    },
    {
      key: "queue",
      label: "Queue",
      render: (row) => (
        <span className="rounded bg-[#F1F5F9] px-2 py-0.5 text-xs font-mono text-[#334155]">
          {row.queue_name}
        </span>
      ),
    },
    {
      key: "status",
      label: "Status",
      render: (row) => <StatusBadge status={row.status} />,
    },
    {
      key: "attempts",
      label: "Progress",
      align: "right",
      numeric: true,
      render: (row) => `${row.progress_percent}% (try ${row.attempt_count})`,
    },
    {
      key: "started_at",
      label: "Started",
      render: (row) => (
        <span className="text-xs text-[#475569]">{formatDateTime(row.started_at)}</span>
      ),
    },
    {
      key: "error",
      label: "Stage / Details",
      render: (row) =>
        row.error_message ? (
          <span className="text-xs text-[#DC2626] line-clamp-2 max-w-xs" title={row.error_message}>
            {row.error_message}
          </span>
        ) : (
          <span className="text-xs text-[#64748B]">
            {row.completed_at
              ? `Completed ${formatDateTime(row.completed_at)}`
              : row.current_stage || "Queued"}
          </span>
        ),
    },
  ];

  if (canReprocess && onReprocess) {
    columns.push({
      key: "actions",
      label: "Actions",
      align: "right",
      render: (row) => (
        <Button
          variant="outline"
          size="sm"
          loading={reprocessingJobId === row.id}
          onClick={(e) => {
            e.stopPropagation();
            onReprocess(row.id);
          }}
          leftIcon={<RotateCw className="h-3.5 w-3.5" aria-hidden="true" />}
        >
          Reprocess
        </Button>
      ),
    });
  }

  return (
    <ResponsiveTable
      caption="Document processing jobs"
      columns={columns}
      data={jobs}
      rowKey={(row) => row.id}
      loading={loading}
      emptyState={
        <EmptyState
          title="No processing jobs matched"
          description="Try clearing filters or upload a document batch to enqueue processing jobs."
        />
      }
    />
  );
}
