"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  CheckCircle2,
  Download,
  GitCompareArrows,
  Play,
  RefreshCw,
} from "lucide-react";
import Link from "next/link";
import { useState } from "react";

import {
  Button,
  Card,
  CardBody,
  CardHeader,
  EmptyState,
  Modal,
  PaginationControls,
  ResponsiveTable,
  Select,
  StatusBadge,
  Textarea,
  type TableColumn,
} from "@/components/ui";
import { documentsApi, reconciliationApi } from "@/lib/api/endpoints";
import {
  formatDateTime,
  truncateId,
} from "@/lib/utils/format";
import { useToast } from "@/providers/toast-provider";
import type {
  ExportFormat,
  ReconciliationItemResponse,
  ReconciliationRecordStatus,
  ReconciliationRunStatus,
  ReconciliationRunSummaryResponse,
} from "@/types/api";

const RUN_STATUS_OPTIONS = [
  { value: "running", label: "Running" },
  { value: "completed", label: "Completed" },
  { value: "partial", label: "Partial" },
  { value: "failed", label: "Failed" },
];

const RECORD_STATUS_OPTIONS = [
  { value: "matched", label: "Matched" },
  { value: "partial_match", label: "Partial Match" },
  { value: "mismatch", label: "Mismatch" },
  { value: "missing_document", label: "Missing Document" },
  { value: "pending", label: "Pending" },
];

export function ReconciliationWorkspace() {
  const toast = useToast();
  const queryClient = useQueryClient();

  const [selectedRunId, setSelectedRunId] = useState<string>("");
  const [runStatusFilter, setRunStatusFilter] = useState<ReconciliationRunStatus | "">("");
  const [runsOffset, setRunsOffset] = useState(0);

  const [recordStatusFilter, setRecordStatusFilter] = useState<ReconciliationRecordStatus | "">("");
  const [needsReviewFilter, setNeedsReviewFilter] = useState<"" | "true" | "false">("");
  const [recordsOffset, setRecordsOffset] = useState(0);

  const [runModalOpen, setRunModalOpen] = useState(false);
  const [includePdfToPdf, setIncludePdfToPdf] = useState(true);
  const [includePdfToSheet, setIncludePdfToSheet] = useState(true);
  const [pickedDocIds, setPickedDocIds] = useState<string[]>([]);

  const [inspectRecord, setInspectRecord] = useState<ReconciliationItemResponse | null>(null);
  const [resolutionNote, setResolutionNote] = useState("");

  const runsQuery = useQuery({
    queryKey: ["reconciliation-runs", { status: runStatusFilter, offset: runsOffset }],
    queryFn: () =>
      reconciliationApi.listRuns({
        status: runStatusFilter,
        limit: 10,
        offset: runsOffset,
      }),
    refetchInterval: (query) => {
      const items = query.state.data?.items ?? [];
      return items.some((run) => run.status === "running") ? 3000 : false;
    },
  });

  const activeRunQuery = useQuery({
    queryKey: ["reconciliation-run-detail", selectedRunId],
    queryFn: () => reconciliationApi.getRunById(selectedRunId),
    enabled: Boolean(selectedRunId),
    refetchInterval: (query) =>
      query.state.data?.status === "running" ? 3000 : false,
  });

  const needsReviewParam =
    needsReviewFilter === "" ? undefined : needsReviewFilter === "true";

  const recordsQuery = useQuery({
    queryKey: [
      "reconciliation-records",
      {
        run_id: selectedRunId || undefined,
        status: recordStatusFilter,
        needs_manual_review: needsReviewParam,
        offset: recordsOffset,
      },
    ],
    queryFn: () =>
      reconciliationApi.listRecords({
        run_id: selectedRunId || undefined,
        status: recordStatusFilter,
        needs_manual_review: needsReviewParam,
        limit: 20,
        offset: recordsOffset,
      }),
  });

  const docsPickerQuery = useQuery({
    queryKey: ["documents", "picker", { limit: 50 }],
    queryFn: () => documentsApi.list({ limit: 50, offset: 0 }),
    enabled: runModalOpen,
  });

  const startRunMutation = useMutation({
    mutationFn: () =>
      reconciliationApi.run({
        document_ids: pickedDocIds.length > 0 ? pickedDocIds : undefined,
        include_pdf_to_pdf: includePdfToPdf,
        include_pdf_to_spreadsheet: includePdfToSheet,
      }),
    onSuccess: (res) => {
      setSelectedRunId(res.run_id);
      setRecordsOffset(0);
      setRunModalOpen(false);
      setPickedDocIds([]);
      toast.success(
        `Reconciliation run ${truncateId(res.run_id, 8)} ${res.status}`,
        `${res.matched_count} matched · ${res.discrepancy_count} discrepancies across ${res.total_checked} checks.`
      );
      void queryClient.invalidateQueries({ queryKey: ["reconciliation-runs"] });
      void queryClient.invalidateQueries({ queryKey: ["reconciliation-records"] });
      void queryClient.invalidateQueries({ queryKey: ["metrics"] });
    },
    onError: (err) => {
      toast.error("Reconciliation run failed", err instanceof Error ? err.message : undefined);
    },
  });

  const resolveMutation = useMutation({
    mutationFn: ({
      recordId,
      mode,
      needsManualReview,
      note,
    }: {
      recordId: string;
      mode: "resolve" | "review";
      needsManualReview: boolean;
      note?: string;
    }) => {
      const body = {
        needs_manual_review: needsManualReview,
        resolution_note: note?.trim() ? note.trim() : null,
      };
      return mode === "resolve"
        ? reconciliationApi.resolveRecord(recordId, body)
        : reconciliationApi.reviewRecord(recordId, body);
    },
    onSuccess: (updated) => {
      toast.success(
        updated.needs_manual_review ? "Review note saved" : "Discrepancy resolved",
        `Record ${truncateId(updated.id, 10)} updated.`
      );
      setInspectRecord(null);
      setResolutionNote("");
      void queryClient.invalidateQueries({ queryKey: ["reconciliation-records"] });
      void queryClient.invalidateQueries({ queryKey: ["reconciliation-run-detail"] });
      void queryClient.invalidateQueries({ queryKey: ["metrics"] });
    },
    onError: (err) => {
      toast.error("Update failed", err instanceof Error ? err.message : undefined);
    },
  });

  async function handleExport(format: ExportFormat) {
    try {
      const filename = await reconciliationApi.export({
        format,
        run_id: selectedRunId || undefined,
        status: recordStatusFilter,
        needs_manual_review: needsReviewParam,
      });
      toast.success("Reconciliation export downloaded", filename);
    } catch (err) {
      toast.error("Export failed", err instanceof Error ? err.message : undefined);
    }
  }

  function togglePickedDoc(docId: string) {
    setPickedDocIds((prev) =>
      prev.includes(docId) ? prev.filter((id) => id !== docId) : [...prev, docId]
    );
  }

  const runColumns: Array<TableColumn<ReconciliationRunSummaryResponse>> = [
    {
      key: "run_id",
      label: "Run ID",
      render: (row) => (
        <span
          className={[
            "font-mono text-xs",
            selectedRunId === row.run_id ? "font-bold text-[#0F4C5C]" : "text-[#334155]",
          ].join(" ")}
        >
          {truncateId(row.run_id, 10)}
        </span>
      ),
    },
    {
      key: "status",
      label: "Status",
      render: (row) => <StatusBadge status={row.status} />,
    },
    {
      key: "scope",
      label: "Scope",
      render: (row) => (
        <span className="text-xs text-[#475569]">
          {[
            row.include_pdf_to_pdf ? "PDF↔PDF" : null,
            row.include_pdf_to_spreadsheet ? "PDF↔Sheet" : null,
          ]
            .filter(Boolean)
            .join(" + ")}
          {row.requested_document_ids.length > 0
            ? ` (${row.requested_document_ids.length} docs)`
            : " (All docs)"}
        </span>
      ),
    },
    {
      key: "total",
      label: "Checked",
      align: "right",
      numeric: true,
      render: (row) => row.total_checked,
    },
    {
      key: "matched",
      label: "Matched",
      align: "right",
      numeric: true,
      render: (row) => <span className="text-[#15803D]">{row.matched_count}</span>,
    },
    {
      key: "mismatches",
      label: "Mismatches",
      align: "right",
      numeric: true,
      render: (row) => (
        <span className={row.mismatch_count > 0 ? "text-[#DC2626]" : "text-[#475569]"}>
          {row.mismatch_count} ({row.needs_review_count} review)
        </span>
      ),
    },
    {
      key: "created_at",
      label: "Created",
      render: (row) => (
        <span className="text-xs text-[#475569]">{formatDateTime(row.created_at)}</span>
      ),
    },
    {
      key: "select",
      label: "View",
      align: "right",
      render: (row) => (
        <Button
          variant={selectedRunId === row.run_id ? "secondary" : "outline"}
          size="sm"
          onClick={(e) => {
            e.stopPropagation();
            setSelectedRunId(selectedRunId === row.run_id ? "" : row.run_id);
            setRecordsOffset(0);
          }}
        >
          {selectedRunId === row.run_id ? "Selected" : "Inspect"}
        </Button>
      ),
    },
  ];

  const recordColumns: Array<TableColumn<ReconciliationItemResponse>> = [
    {
      key: "type",
      label: "Check Type",
      render: (row) => (
        <span className="rounded bg-[#F1F5F9] px-2 py-0.5 text-xs font-mono text-[#334155]">
          {row.verification_type}
        </span>
      ),
    },
    {
      key: "docs",
      label: "Documents",
      render: (row) => (
        <div className="flex flex-wrap items-center gap-1.5 text-xs font-mono">
          <Link
            href={`/documents/${row.source_document_id}`}
            className="text-[#0F4C5C] hover:underline"
          >
            {truncateId(row.source_document_id, 8)}
          </Link>
          <span className="text-[#94A3B8]">↔</span>
          {row.target_document_id ? (
            <Link
              href={`/documents/${row.target_document_id}`}
              className="text-[#0F4C5C] hover:underline"
            >
              {truncateId(row.target_document_id, 8)}
            </Link>
          ) : (
            <span className="text-[#64748B]">None</span>
          )}
        </div>
      ),
    },
    {
      key: "status",
      label: "Status",
      render: (row) => (
        <div className="flex flex-wrap gap-1.5">
          <StatusBadge status={row.status} />
          {row.needs_manual_review ? <StatusBadge status="needs_review" /> : null}
        </div>
      ),
    },
    {
      key: "provenance",
      label: "Provenance",
      render: (row) => (
        <span className="text-xs text-[#475569]">{row.target_provenance || "Matched record"}</span>
      ),
    },
    {
      key: "discrepancies",
      label: "Findings",
      render: (row) => (
        <span className="text-xs text-[#475569]">
          {row.discrepancies.length === 0
            ? "No field discrepancies"
            : row.discrepancies[0]}
        </span>
      ),
    },
    {
      key: "actions",
      label: "Resolution",
      align: "right",
      render: (row) => (
        <Button
          variant="outline"
          size="sm"
          onClick={() => {
            setInspectRecord(row);
            setResolutionNote(row.resolution_note ?? "");
          }}
        >
          {row.needs_manual_review ? "Review & Resolve" : "Details"}
        </Button>
      ),
    },
  ];

  return (
    <div className="space-y-6">
      {/* Runs Overview */}
      <Card>
        <CardHeader
          title="Reconciliation Runs"
          description="Trigger PDF-to-PDF duplicate checks and PDF-to-spreadsheet ledger cross-verifications."
          actions={
            <div className="flex flex-wrap items-center gap-2.5">
              <Button
                variant="outline"
                size="sm"
                loading={runsQuery.isFetching}
                onClick={() => void runsQuery.refetch()}
                leftIcon={<RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />}
              >
                Refresh
              </Button>
              <Button
                variant="primary"
                size="md"
                onClick={() => setRunModalOpen(true)}
                leftIcon={<Play className="h-4 w-4" aria-hidden="true" />}
              >
                New Reconciliation Run
              </Button>
            </div>
          }
        />
        <CardBody className="space-y-4">
          <div className="flex flex-wrap items-end justify-between gap-4">
            <div className="w-full sm:w-64">
              <Select
                label="Run Status Filter"
                value={runStatusFilter}
                placeholder="All run statuses"
                options={RUN_STATUS_OPTIONS}
                onChange={(e) => {
                  setRunStatusFilter(e.target.value as ReconciliationRunStatus | "");
                  setRunsOffset(0);
                }}
              />
            </div>
            {selectedRunId ? (
              <div className="flex items-center gap-3 rounded-[10px] border border-[#B2DDD5] bg-[#E6F4F1] px-3.5 py-2 text-xs text-[#0F4C5C]">
                <span>
                  Viewing Run <strong className="font-mono">{truncateId(selectedRunId, 12)}</strong>
                  {activeRunQuery.data ? ` (${activeRunQuery.data.status})` : ""}
                </span>
                <button
                  type="button"
                  onClick={() => {
                    setSelectedRunId("");
                    setRecordsOffset(0);
                  }}
                  className="font-semibold underline cursor-pointer"
                >
                  Show all runs
                </button>
              </div>
            ) : null}
          </div>

          <ResponsiveTable
            caption="Reconciliation execution runs"
            columns={runColumns}
            data={runsQuery.data?.items ?? []}
            rowKey={(row) => row.run_id}
            loading={runsQuery.isLoading}
            onRowClick={(row) => {
              setSelectedRunId(selectedRunId === row.run_id ? "" : row.run_id);
              setRecordsOffset(0);
            }}
            emptyState={
              <EmptyState
                icon={<GitCompareArrows className="h-6 w-6" />}
                title="No reconciliation runs yet"
                description="Start a reconciliation run to compare invoices across PDFs and accounting spreadsheets."
                action={
                  <Button variant="primary" onClick={() => setRunModalOpen(true)}>
                    Start First Run
                  </Button>
                }
              />
            }
          />

          <PaginationControls
            total={runsQuery.data?.total ?? 0}
            limit={10}
            offset={runsOffset}
            onOffsetChange={setRunsOffset}
          />
        </CardBody>
      </Card>

      {/* Discrepancy & Record Review Table */}
      <Card>
        <CardHeader
          title={
            selectedRunId
              ? `Comparisons for Run ${truncateId(selectedRunId, 10)}`
              : "All Reconciliation Comparisons"
          }
          description="Review mismatched fields, audit tolerances, and mark findings resolved."
          actions={
            <div className="flex flex-wrap gap-2">
              <Button
                variant="outline"
                size="sm"
                onClick={() => void handleExport("csv")}
                leftIcon={<Download className="h-3.5 w-3.5" aria-hidden="true" />}
              >
                Export CSV
              </Button>
              <Button
                variant="outline"
                size="sm"
                onClick={() => void handleExport("json")}
                leftIcon={<Download className="h-3.5 w-3.5" aria-hidden="true" />}
              >
                Export JSON
              </Button>
            </div>
          }
        />
        <CardBody className="space-y-4">
          <div className="grid gap-4 sm:grid-cols-2 lg:max-w-xl">
            <Select
              label="Comparison Status"
              value={recordStatusFilter}
              placeholder="All comparison statuses"
              options={RECORD_STATUS_OPTIONS}
              onChange={(e) => {
                setRecordStatusFilter(e.target.value as ReconciliationRecordStatus | "");
                setRecordsOffset(0);
              }}
            />
            <Select
              label="Manual Review Flag"
              value={needsReviewFilter}
              placeholder="All items"
              options={[
                { value: "true", label: "Needs review only" },
                { value: "false", label: "Resolved / clear only" },
              ]}
              onChange={(e) => {
                setNeedsReviewFilter(e.target.value as "" | "true" | "false");
                setRecordsOffset(0);
              }}
            />
          </div>

          <ResponsiveTable
            caption="Reconciliation comparison records"
            columns={recordColumns}
            data={recordsQuery.data?.items ?? []}
            rowKey={(row) => row.id}
            loading={recordsQuery.isLoading}
            emptyState={
              <EmptyState
                icon={<CheckCircle2 className="h-6 w-6" />}
                title="No comparison records matched"
                description="No reconciliation discrepancies matched the active filters."
              />
            }
          />

          <PaginationControls
            total={recordsQuery.data?.total ?? 0}
            limit={20}
            offset={recordsOffset}
            onOffsetChange={setRecordsOffset}
          />
        </CardBody>
      </Card>

      {/* Start Run Modal */}
      <Modal
        open={runModalOpen}
        onClose={() => setRunModalOpen(false)}
        title="Start New Reconciliation Run"
        description="Select comparison types and optionally scope to specific documents."
        size="lg"
        footer={
          <>
            <Button variant="outline" onClick={() => setRunModalOpen(false)}>
              Cancel
            </Button>
            <Button
              variant="primary"
              loading={startRunMutation.isPending}
              disabled={!includePdfToPdf && !includePdfToSheet}
              onClick={() => startRunMutation.mutate()}
              leftIcon={<Play className="h-4 w-4" aria-hidden="true" />}
            >
              Execute Run
            </Button>
          </>
        }
      >
        <div className="space-y-5">
          <div className="space-y-2.5">
            <p className="text-sm font-semibold text-[#0F172A]">Comparison Rules</p>
            <label className="flex items-center gap-2.5 text-sm text-[#1E293B] cursor-pointer">
              <input
                type="checkbox"
                checked={includePdfToPdf}
                onChange={(e) => setIncludePdfToPdf(e.target.checked)}
                className="h-4 w-4 rounded border-[#CBD5E1] text-[#0F4C5C]"
              />
              <span>Include PDF-to-PDF duplicate & header/amount cross-checks</span>
            </label>
            <label className="flex items-center gap-2.5 text-sm text-[#1E293B] cursor-pointer">
              <input
                type="checkbox"
                checked={includePdfToSheet}
                onChange={(e) => setIncludePdfToSheet(e.target.checked)}
                className="h-4 w-4 rounded border-[#CBD5E1] text-[#0F4C5C]"
              />
              <span>Include PDF-to-Spreadsheet (CSV/XLSX) ledger matching</span>
            </label>
          </div>

          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <p className="text-sm font-semibold text-[#0F172A]">
                Target Documents ({pickedDocIds.length === 0 ? "All accessible" : `${pickedDocIds.length} selected`})
              </p>
              {pickedDocIds.length > 0 ? (
                <button
                  type="button"
                  onClick={() => setPickedDocIds([])}
                  className="text-xs font-medium text-[#0F4C5C] hover:underline cursor-pointer"
                >
                  Clear selection (run all)
                </button>
              ) : null}
            </div>

            <div className="max-h-56 overflow-y-auto rounded-[10px] border border-[#E2E8F0] divide-y divide-[#F1F5F9]">
              {(docsPickerQuery.data?.items ?? []).map((doc) => (
                <label
                  key={doc.id}
                  className="flex items-center justify-between gap-3 px-3.5 py-2.5 text-sm hover:bg-[#F8FAFC] cursor-pointer"
                >
                  <div className="flex min-w-0 items-center gap-2.5">
                    <input
                      type="checkbox"
                      checked={pickedDocIds.includes(doc.id)}
                      onChange={() => togglePickedDoc(doc.id)}
                      className="h-4 w-4 rounded border-[#CBD5E1] text-[#0F4C5C]"
                    />
                    <span className="truncate font-medium text-[#0F172A]">
                      {doc.original_filename}
                    </span>
                  </div>
                  <div className="flex items-center gap-2 shrink-0">
                    <span className="rounded bg-[#F1F5F9] px-1.5 py-0.5 text-[11px] font-mono uppercase">
                      {doc.detected_format}
                    </span>
                    <StatusBadge status={doc.status} />
                  </div>
                </label>
              ))}
              {!docsPickerQuery.isLoading && (docsPickerQuery.data?.items ?? []).length === 0 ? (
                <p className="p-4 text-xs text-[#64748B]">No documents uploaded yet.</p>
              ) : null}
            </div>
          </div>
        </div>
      </Modal>

      {/* Inspect / Resolve Modal */}
      <Modal
        open={Boolean(inspectRecord)}
        onClose={() => setInspectRecord(null)}
        title="Reconciliation Comparison Details"
        description={
          inspectRecord
            ? `Type: ${inspectRecord.verification_type}${inspectRecord.target_provenance ? ` · ${inspectRecord.target_provenance}` : ""}`
            : undefined
        }
        size="lg"
        footer={
          inspectRecord ? (
            <>
              <Button variant="outline" onClick={() => setInspectRecord(null)}>
                Close
              </Button>
              <Button
                variant="secondary"
                loading={resolveMutation.isPending}
                onClick={() =>
                  resolveMutation.mutate({
                    recordId: inspectRecord.id,
                    mode: "review",
                    needsManualReview: true,
                    note: resolutionNote,
                  })
                }
              >
                Flag / Save Review Note
              </Button>
              <Button
                variant="primary"
                loading={resolveMutation.isPending}
                onClick={() =>
                  resolveMutation.mutate({
                    recordId: inspectRecord.id,
                    mode: "resolve",
                    needsManualReview: false,
                    note: resolutionNote,
                  })
                }
              >
                Mark Resolved
              </Button>
            </>
          ) : undefined
        }
      >
        {inspectRecord ? (
          <div className="space-y-5">
            <div className="flex flex-wrap items-center justify-between gap-3 rounded-[10px] border border-[#E2E8F0] bg-[#F8FAFC] p-3.5 text-xs">
              <div>
                <span className="text-[#64748B]">Source Document: </span>
                <Link
                  href={`/documents/${inspectRecord.source_document_id}`}
                  className="font-mono font-semibold text-[#0F4C5C] hover:underline"
                >
                  {inspectRecord.source_document_id}
                </Link>
              </div>
              {inspectRecord.target_document_id ? (
                <div>
                  <span className="text-[#64748B]">Target Document: </span>
                  <Link
                    href={`/documents/${inspectRecord.target_document_id}`}
                    className="font-mono font-semibold text-[#0F4C5C] hover:underline"
                  >
                    {inspectRecord.target_document_id}
                  </Link>
                </div>
              ) : null}
              <StatusBadge status={inspectRecord.status} />
            </div>

            {inspectRecord.discrepancies.length === 0 ? (
              <div className="rounded-[10px] border border-[#A7F3D0] bg-[#ECFDF5] p-3.5 text-sm text-[#065F46]">
                No field-level discrepancies recorded between these documents.
              </div>
            ) : (
              <div className="space-y-2">
                <p className="text-sm font-semibold text-[#0F172A]">Discrepancy Findings</p>
                <ul className="space-y-1.5 rounded-[10px] border border-[#FECACA] bg-[#FEF2F2] p-3.5 text-xs text-[#991B1B] list-disc pl-6">
                  {inspectRecord.discrepancies.map((item, idx) => (
                    <li key={`disc-${idx}`}>{item}</li>
                  ))}
                </ul>
              </div>
            )}

            <Textarea
              label="Reviewer Resolution Note"
              rows={3}
              placeholder="Explain why discrepancy is resolved (for example, approved currency rounding variance or supplier name alias)..."
              value={resolutionNote}
              onChange={(e) => setResolutionNote(e.target.value)}
            />
          </div>
        ) : null}
      </Modal>
    </div>
  );
}
