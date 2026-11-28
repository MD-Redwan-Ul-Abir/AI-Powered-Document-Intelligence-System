"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FileText, RefreshCw, RotateCw, Trash2, UploadCloud } from "lucide-react";
import Link from "next/link";
import { useState } from "react";

import {
  Button,
  Card,
  CardBody,
  ConfirmDialog,
  EmptyState,
  PaginationControls,
  ResponsiveTable,
  Select,
  StatusBadge,
  type TableColumn,
} from "@/components/ui";
import { documentsApi } from "@/lib/api/endpoints";
import { formatBytes, formatDateTime } from "@/lib/utils/format";
import { useAuth } from "@/providers/auth-provider";
import { useToast } from "@/providers/toast-provider";
import type { DocumentStatus, DocumentSummaryResponse } from "@/types/api";

const STATUS_OPTIONS = [
  { value: "pending", label: "Pending" },
  { value: "queued", label: "Queued" },
  { value: "processing", label: "Processing" },
  { value: "completed", label: "Completed" },
  { value: "needs_review", label: "Needs Review" },
  { value: "failed", label: "Failed" },
];

const FORMAT_OPTIONS = [
  { value: "pdf", label: "PDF" },
  { value: "jpeg", label: "JPEG" },
  { value: "png", label: "PNG" },
  { value: "tiff", label: "TIFF" },
  { value: "xlsx", label: "XLSX" },
  { value: "xls", label: "XLS" },
  { value: "csv", label: "CSV" },
];

export function DocumentsConsole() {
  const { hasRole } = useAuth();
  const isOperator = hasRole("operator");
  const isReviewer = hasRole("reviewer");
  const isAdmin = hasRole("admin");
  const queryClient = useQueryClient();
  const toast = useToast();

  const [status, setStatus] = useState<DocumentStatus | "">("");
  const [format, setFormat] = useState<string>("");
  const [offset, setOffset] = useState(0);
  const limit = 20;

  const [reprocessingId, setReprocessingId] = useState<string | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<DocumentSummaryResponse | null>(null);

  const docsQuery = useQuery({
    queryKey: ["documents", { status, format, limit, offset }],
    queryFn: () => documentsApi.list({ status, format, limit, offset }),
    refetchInterval: (query) => {
      const items = query.state.data?.items ?? [];
      const anyActive = items.some((d) =>
        ["pending", "queued", "processing"].includes(d.status.toLowerCase())
      );
      return anyActive ? 4000 : false;
    },
  });

  const reprocessMutation = useMutation({
    mutationFn: (docId: string) => documentsApi.reprocess(docId, true),
    onMutate: (docId) => setReprocessingId(docId),
    onSuccess: (job) => {
      toast.success("Reprocess queued", `Job ${job.id.slice(0, 8)} queued on ${job.queue_name}.`);
      void queryClient.invalidateQueries({ queryKey: ["documents"] });
      void queryClient.invalidateQueries({ queryKey: ["jobs"] });
    },
    onError: (err) => {
      toast.error("Reprocess failed", err instanceof Error ? err.message : undefined);
    },
    onSettled: () => setReprocessingId(null),
  });

  const deleteMutation = useMutation({
    mutationFn: (docId: string) => documentsApi.deleteDocument(docId),
    onSuccess: () => {
      toast.success(
        "Document deleted",
        `${deleteTarget?.original_filename ?? "Document"} has been removed.`
      );
      setDeleteTarget(null);
      void queryClient.invalidateQueries({ queryKey: ["documents"] });
      void queryClient.invalidateQueries({ queryKey: ["metrics"] });
    },
    onError: (err) => {
      toast.error("Delete failed", err instanceof Error ? err.message : undefined);
    },
  });

  const columns: Array<TableColumn<DocumentSummaryResponse>> = [
    {
      key: "filename",
      label: "Filename",
      render: (row) => (
        <Link
          href={`/documents/${row.id}`}
          className="font-semibold text-[#0F4C5C] hover:underline break-all"
        >
          {row.original_filename}
        </Link>
      ),
    },
    {
      key: "format",
      label: "Format",
      render: (row) => (
        <span className="rounded bg-[#F1F5F9] px-2 py-0.5 text-xs font-mono uppercase text-[#334155]">
          {row.detected_format}
        </span>
      ),
    },
    {
      key: "status",
      label: "Status",
      render: (row) => <StatusBadge status={row.status} />,
    },
    {
      key: "size",
      label: "File Size",
      align: "right",
      numeric: true,
      render: (row) => formatBytes(row.file_size_bytes),
    },
    {
      key: "created_at",
      label: "Created",
      render: (row) => (
        <span className="text-xs text-[#475569]">{formatDateTime(row.created_at)}</span>
      ),
    },
    {
      key: "actions",
      label: "Actions",
      align: "right",
      render: (row) => (
        <div className="inline-flex flex-wrap items-center justify-end gap-2">
          <Link
            href={`/documents/${row.id}`}
            className="inline-flex min-h-8 items-center rounded-[8px] border border-[#E2E8F0] bg-white px-2.5 py-1 text-xs font-medium text-[#1E293B] hover:bg-[#F1F5F9]"
          >
            Inspect
          </Link>
          {isReviewer ? (
            <Button
              variant="outline"
              size="sm"
              loading={reprocessingId === row.id}
              onClick={() => reprocessMutation.mutate(row.id)}
              leftIcon={<RotateCw className="h-3.5 w-3.5" aria-hidden="true" />}
            >
              Reprocess
            </Button>
          ) : null}
          {isAdmin ? (
            <Button
              variant="ghost"
              size="sm"
              aria-label={`Delete ${row.original_filename}`}
              onClick={() => setDeleteTarget(row)}
              className="text-[#DC2626] hover:bg-[#FEF2F2] hover:text-[#B91C1C]"
            >
              <Trash2 className="h-4 w-4" aria-hidden="true" />
            </Button>
          ) : null}
        </div>
      ),
    },
  ];

  const items = docsQuery.data?.items ?? [];
  const total = docsQuery.data?.total ?? 0;

  return (
    <div className="space-y-6">
      <Card>
        <CardBody className="flex flex-wrap items-end justify-between gap-4">
          <div className="grid flex-1 gap-4 sm:grid-cols-2 md:max-w-lg">
            <Select
              label="Status"
              value={status}
              placeholder="All statuses"
              options={STATUS_OPTIONS}
              onChange={(e) => {
                setStatus(e.target.value as DocumentStatus | "");
                setOffset(0);
              }}
            />
            <Select
              label="Format"
              value={format}
              placeholder="All formats"
              options={FORMAT_OPTIONS}
              onChange={(e) => {
                setFormat(e.target.value);
                setOffset(0);
              }}
            />
          </div>

          <div className="flex flex-wrap items-center gap-2.5">
            <Button
              variant="outline"
              size="md"
              onClick={() => void docsQuery.refetch()}
              loading={docsQuery.isFetching}
              leftIcon={<RefreshCw className="h-4 w-4" aria-hidden="true" />}
            >
              Refresh
            </Button>
            {isOperator ? (
              <Link
                href="/upload"
                className="inline-flex min-h-11 items-center gap-2 rounded-[10px] bg-[#0F4C5C] px-4 py-2 text-sm font-medium text-white hover:bg-[#0B3945]"
              >
                <UploadCloud className="h-4 w-4" aria-hidden="true" />
                Upload Documents
              </Link>
            ) : null}
          </div>
        </CardBody>
      </Card>

      <ResponsiveTable
        caption="Ingested financial documents"
        columns={columns}
        data={items}
        rowKey={(row) => row.id}
        loading={docsQuery.isLoading}
        emptyState={
          <EmptyState
            icon={<FileText className="h-6 w-6" />}
            title="No matching documents"
            description="No documents matched the active status or format filter."
            action={
              status || format ? (
                <Button
                  variant="outline"
                  onClick={() => {
                    setStatus("");
                    setFormat("");
                    setOffset(0);
                  }}
                >
                  Clear Filters
                </Button>
              ) : undefined
            }
          />
        }
      />

      <PaginationControls
        total={total}
        limit={limit}
        offset={offset}
        onOffsetChange={setOffset}
      />

      <ConfirmDialog
        open={Boolean(deleteTarget)}
        onClose={() => setDeleteTarget(null)}
        onConfirm={() => {
          if (deleteTarget) deleteMutation.mutate(deleteTarget.id);
        }}
        title="Delete document?"
        description={`"${deleteTarget?.original_filename ?? ""}" will be soft-deleted along with active workspace visibility. Audit records remain preserved.`}
        confirmLabel="Delete Document"
        tone="danger"
        loading={deleteMutation.isPending}
      />
    </div>
  );
}
