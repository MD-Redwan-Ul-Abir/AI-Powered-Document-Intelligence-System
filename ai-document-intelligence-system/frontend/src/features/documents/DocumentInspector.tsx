"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowLeft,
  Download,
  FileSpreadsheet,
  History,
  RotateCw,
  Trash2,
} from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";

import { AppShell } from "@/components/layout/AppShell";
import {
  Button,
  Card,
  CardBody,
  CardHeader,
  ConfirmDialog,
  EmptyState,
  Skeleton,
  StatusBadge,
} from "@/components/ui";
import { AuditTimeline } from "@/features/documents/AuditTimeline";
import { InvoiceEditorForm } from "@/features/documents/InvoiceEditorForm";
import { ProcessingTable } from "@/features/documents/ProcessingTable";
import { ValidationAlerts } from "@/features/documents/ValidationAlerts";
import { documentsApi, extractionsApi, jobsApi } from "@/lib/api/endpoints";
import {
  formatBytes,
  formatDateTime,
  formatPercent,
  truncateId,
} from "@/lib/utils/format";
import { useAuth } from "@/providers/auth-provider";
import { useToast } from "@/providers/toast-provider";
import type {
  AuditExportFormat,
  ExportFormat,
  ManualCorrectionRequest,
} from "@/types/api";

export function DocumentInspector({ documentId }: { documentId: string }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const toast = useToast();
  const { hasRole, isAuthenticated } = useAuth();
  const isReviewer = hasRole("reviewer");
  const isAdmin = hasRole("admin");

  const [selectedExtractionIdx, setSelectedExtractionIdx] = useState(0);
  const [activeTab, setActiveTab] = useState<"editor" | "jobs" | "history" | "audit">("editor");
  const [deleteConfirmOpen, setDeleteConfirmOpen] = useState(false);
  const [reprocessingJobId, setReprocessingJobId] = useState<string | null>(null);

  const detailQuery = useQuery({
    queryKey: ["document", documentId],
    queryFn: () => documentsApi.getById(documentId),
    enabled: isAuthenticated,
    refetchInterval: (query) => {
      const status = query.state.data?.status;
      return status && ["pending", "queued", "processing"].includes(status) ? 3500 : false;
    },
  });

  const detail = detailQuery.data;
  const doc = detail;
  const extractions = detail?.extractions ?? [];
  const activeExtraction =
    extractions[Math.min(selectedExtractionIdx, Math.max(0, extractions.length - 1))] ?? null;

  const extractionHistoryQuery = useQuery({
    queryKey: ["extraction-history", activeExtraction?.id],
    queryFn: () => extractionsApi.history(activeExtraction!.id),
    enabled: Boolean(isAuthenticated && isReviewer && activeExtraction?.id),
  });

  const docAuditQuery = useQuery({
    queryKey: ["document-audit-logs", documentId],
    queryFn: () => documentsApi.listAuditLogs(documentId),
    enabled: Boolean(isAuthenticated && isReviewer),
  });

  const correctMutation = useMutation({
    mutationFn: ({
      extractionId,
      payload,
    }: {
      extractionId: string;
      payload: ManualCorrectionRequest;
    }) => extractionsApi.correct(extractionId, payload),
    onSuccess: async (updated) => {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["document", documentId] }),
        queryClient.invalidateQueries({ queryKey: ["extraction-history", updated.id] }),
        queryClient.invalidateQueries({ queryKey: ["document-audit-logs", documentId] }),
        queryClient.invalidateQueries({ queryKey: ["extractions"] }),
        queryClient.invalidateQueries({ queryKey: ["documents"] }),
        queryClient.invalidateQueries({ queryKey: ["metrics"] }),
      ]);
      await queryClient.refetchQueries({ queryKey: ["document", documentId], type: "active" });
      router.refresh();
      if (updated.is_valid && !updated.needs_manual_review) {
        toast.success("Extraction saved", `Updated to version v${updated.version} · All checks valid.`);
      } else {
        toast.warning(
          `Saved revision v${updated.version}`,
          "Remaining validation alerts require attention."
        );
      }
    },
  });

  const reprocessDocMutation = useMutation({
    mutationFn: () => documentsApi.reprocess(documentId, true),
    onSuccess: (job) => {
      toast.success("Reprocess queued", `Job ${truncateId(job.id, 10)} queued.`);
      void queryClient.invalidateQueries({ queryKey: ["document", documentId] });
      void queryClient.invalidateQueries({ queryKey: ["jobs"] });
    },
    onError: (err) => toast.error("Reprocess failed", err instanceof Error ? err.message : undefined),
  });

  const reprocessJobMutation = useMutation({
    mutationFn: (jobId: string) => jobsApi.reprocess(jobId, true),
    onMutate: (jobId) => setReprocessingJobId(jobId),
    onSuccess: () => {
      toast.success("Job queued for reprocessing");
      void queryClient.invalidateQueries({ queryKey: ["document", documentId] });
    },
    onError: (err) => toast.error("Job reprocess failed", err instanceof Error ? err.message : undefined),
    onSettled: () => setReprocessingJobId(null),
  });

  const deleteMutation = useMutation({
    mutationFn: () => documentsApi.deleteDocument(documentId),
    onSuccess: () => {
      toast.success("Document deleted");
      void queryClient.invalidateQueries({ queryKey: ["documents"] });
      router.push("/documents");
    },
    onError: (err) => toast.error("Delete failed", err instanceof Error ? err.message : undefined),
  });

  async function handleExportExtractions(format: ExportFormat) {
    try {
      const filename = await extractionsApi.export({ format, document_id: documentId });
      toast.success("Export downloaded", filename);
    } catch (err) {
      toast.error("Export failed", err instanceof Error ? err.message : undefined);
    }
  }

  async function handleExportAudit(format: AuditExportFormat) {
    try {
      const filename = await documentsApi.exportAuditLogs(documentId, format);
      toast.success("Audit export downloaded", filename);
    } catch (err) {
      toast.error("Audit export failed", err instanceof Error ? err.message : undefined);
    }
  }

  return (
    <AppShell
      title={doc?.original_filename ?? "Document Inspector"}
      description={doc ? `Format: ${doc.detected_format.toUpperCase()} · ${formatBytes(doc.file_size_bytes)}` : "Loading document metadata..."}
      actions={
        <div className="flex flex-wrap items-center gap-2">
          <Link
            href="/documents"
            className="inline-flex min-h-9 items-center gap-1.5 rounded-[8px] border border-[#E2E8F0] bg-white px-3 py-1.5 text-sm font-medium text-[#1E293B] hover:bg-[#F1F5F9]"
          >
            <ArrowLeft className="h-4 w-4" aria-hidden="true" />
            Documents
          </Link>
          {isReviewer ? (
            <Button
              variant="secondary"
              size="sm"
              loading={reprocessDocMutation.isPending}
              onClick={() => reprocessDocMutation.mutate()}
              leftIcon={<RotateCw className="h-3.5 w-3.5" aria-hidden="true" />}
            >
              Reprocess
            </Button>
          ) : null}
          {isAdmin ? (
            <Button
              variant="danger"
              size="sm"
              onClick={() => setDeleteConfirmOpen(true)}
              leftIcon={<Trash2 className="h-3.5 w-3.5" aria-hidden="true" />}
            >
              Delete
            </Button>
          ) : null}
        </div>
      }
    >
      {detailQuery.isLoading ? (
        <div className="space-y-4">
          <Skeleton className="h-28 w-full" />
          <Skeleton className="h-96 w-full" />
        </div>
      ) : detailQuery.isError || !doc ? (
        <EmptyState
          title="Document unavailable"
          description={
            detailQuery.error instanceof Error
              ? detailQuery.error.message
              : "Could not load the requested document."
          }
          action={
            <Link
              href="/documents"
              className="inline-flex min-h-10 items-center rounded-[10px] bg-[#0F4C5C] px-4 py-2 text-sm font-medium text-white"
            >
              Return to Documents
            </Link>
          }
        />
      ) : (
        <div className="space-y-6">
          {/* Overview Banner */}
          <Card>
            <CardBody className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
              <div>
                <p className="text-xs font-medium text-[#64748B]">Processing Status</p>
                <div className="mt-1.5">
                  <StatusBadge status={doc.status} />
                </div>
              </div>
              <div>
                <p className="text-xs font-medium text-[#64748B]">Document UUID</p>
                <p className="mt-1.5 font-mono text-xs text-[#0F172A] break-all">{doc.id}</p>
              </div>
              <div>
                <p className="text-xs font-medium text-[#64748B]">Uploaded At</p>
                <p className="mt-1.5 text-sm text-[#0F172A]">{formatDateTime(doc.created_at)}</p>
              </div>
              <div>
                <p className="text-xs font-medium text-[#64748B]">Extractions & Exports</p>
                <div className="mt-1.5 flex flex-wrap gap-2">
                  <span className="rounded-md bg-[#F1F5F9] px-2.5 py-1 text-xs font-semibold text-[#0F172A] tabular-nums">
                    {extractions.length} record{extractions.length === 1 ? "" : "s"}
                  </span>
                  {isReviewer ? (
                    <>
                      <Button
                        variant="outline"
                        size="sm"
                        onClick={() => void handleExportExtractions("csv")}
                        leftIcon={<Download className="h-3.5 w-3.5" aria-hidden="true" />}
                      >
                        CSV
                      </Button>
                      <Button
                        variant="outline"
                        size="sm"
                        onClick={() => void handleExportExtractions("json")}
                        leftIcon={<Download className="h-3.5 w-3.5" aria-hidden="true" />}
                      >
                        JSON
                      </Button>
                    </>
                  ) : null}
                </div>
              </div>
            </CardBody>
          </Card>

          {/* Navigation Tabs */}
          <div className="flex flex-wrap items-center gap-2 border-b border-[#E2E8F0] pb-3">
            {[
              { id: "editor", label: `Structured Extraction (${extractions.length})` },
              { id: "jobs", label: `Processing Jobs (${detail.jobs.length})` },
              ...(isReviewer
                ? [
                    {
                      id: "history",
                      label: `Field History (${extractionHistoryQuery.data?.length ?? 0})`,
                    },
                    {
                      id: "audit",
                      label: `Document Audit Trail (${docAuditQuery.data?.length ?? 0})`,
                    },
                  ]
                : []),
            ].map((tab) => {
              const selected = activeTab === tab.id;
              return (
                <button
                  key={tab.id}
                  type="button"
                  onClick={() => setActiveTab(tab.id as typeof activeTab)}
                  className={[
                    "min-h-10 rounded-[10px] px-4 py-2 text-sm font-medium transition-colors cursor-pointer",
                    selected
                      ? "bg-[#0F4C5C] text-white"
                      : "bg-white text-[#475569] border border-[#E2E8F0] hover:bg-[#F1F5F9]",
                  ].join(" ")}
                >
                  {tab.label}
                </button>
              );
            })}
          </div>

          {activeTab === "editor" ? (
            extractions.length === 0 ? (
              <EmptyState
                icon={<FileSpreadsheet className="h-6 w-6" />}
                title="No extractions available yet"
                description="If this document was just uploaded or reprocessed, check the Processing Jobs tab."
              />
            ) : (
              <div className="space-y-5">
                {extractions.length > 1 ? (
                  <div className="flex flex-wrap gap-2">
                    {extractions.map((item, idx) => (
                      <button
                        key={item.id}
                        type="button"
                        onClick={() => setSelectedExtractionIdx(idx)}
                        className={[
                          "rounded-[10px] border px-3 py-1.5 text-xs font-medium transition-colors cursor-pointer",
                          idx === selectedExtractionIdx
                            ? "border-[#0F4C5C] bg-[#E6F4F1] text-[#0F4C5C]"
                            : "border-[#E2E8F0] bg-white text-[#475569] hover:bg-[#F8FAFC]",
                        ].join(" ")}
                      >
                        Record #{idx + 1} · {item.invoice_number || truncateId(item.id, 8)}
                      </button>
                    ))}
                  </div>
                ) : null}

                {activeExtraction ? (
                  <div className="grid gap-6 xl:grid-cols-3">
                    <div className="space-y-4 xl:col-span-1">
                      <Card>
                        <CardHeader
                          title="Validation & Confidence"
                          actions={<StatusBadge status={activeExtraction.is_valid ? "valid" : "needs_review"} />}
                        />
                        <CardBody className="space-y-4">
                          <div className="grid grid-cols-2 gap-3 rounded-[10px] border border-[#E2E8F0] bg-[#F8FAFC] p-3 text-xs">
                            <div>
                              <p className="text-[#64748B]">OCR Confidence</p>
                              <p className="mt-0.5 text-sm font-semibold text-[#0F172A] tabular-nums">
                                {formatPercent(doc.ocr_confidence)}
                              </p>
                            </div>
                            <div>
                              <p className="text-[#64748B]">Source Location</p>
                              <p className="mt-0.5 font-mono text-[#0F172A] truncate">
                                {activeExtraction.source_location || `Record #${activeExtraction.record_index}`}
                              </p>
                            </div>
                            <div>
                              <p className="text-[#64748B]">Version</p>
                              <p className="mt-0.5 font-mono text-[#0F172A]">
                                v{activeExtraction.version}
                              </p>
                            </div>
                            <div>
                              <p className="text-[#64748B]">Last Updated</p>
                              <p className="mt-0.5 text-[#0F172A]">
                                {formatDateTime(activeExtraction.updated_at)}
                              </p>
                            </div>
                          </div>

                          <ValidationAlerts
                            isValid={activeExtraction.is_valid}
                            needsManualReview={activeExtraction.needs_manual_review}
                            issues={activeExtraction.validation_issues ?? []}
                            uncertainFields={activeExtraction.uncertain_fields ?? []}
                          />
                        </CardBody>
                      </Card>
                    </div>

                    <Card className="xl:col-span-2">
                      <CardHeader
                        title="Structured Fields & Manual Correction"
                        description="Review normalized financial totals and line items. Optimistic locking protects against stale overwrites."
                      />
                      <CardBody>
                        <InvoiceEditorForm
                          extraction={activeExtraction}
                          canEdit={isReviewer}
                          saving={correctMutation.isPending}
                          onReloadLatest={() => detailQuery.refetch()}
                          onSave={async (payload) => {
                            return await correctMutation.mutateAsync({
                              extractionId: activeExtraction.id,
                              payload,
                            });
                          }}
                        />
                      </CardBody>
                    </Card>
                  </div>
                ) : null}
              </div>
            )
          ) : null}

          {activeTab === "jobs" ? (
            <ProcessingTable
              jobs={detail.jobs}
              canReprocess={isReviewer}
              reprocessingJobId={reprocessingJobId}
              onReprocess={(jobId) => reprocessJobMutation.mutate(jobId)}
            />
          ) : null}

          {activeTab === "history" && isReviewer ? (
            <Card>
              <CardHeader
                title="Extraction Version History"
                description="Field-by-field before/after diffs recorded on every correction."
                actions={<History className="h-4 w-4 text-[#64748B]" aria-hidden="true" />}
              />
              <CardBody>
                <AuditTimeline
                  entries={extractionHistoryQuery.data ?? []}
                  emptyTitle="No manual corrections recorded"
                  emptyDescription="Once a reviewer saves an extraction edit, each diff version appears here."
                />
              </CardBody>
            </Card>
          ) : null}

          {activeTab === "audit" && isReviewer ? (
            <Card>
              <CardHeader
                title="Document Audit Logs"
                description="Immutable ledger of ingestion, worker completion, corrections, and reconciliation events."
                actions={
                  <div className="flex flex-wrap gap-2">
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={() => void handleExportAudit("csv")}
                      leftIcon={<Download className="h-3.5 w-3.5" aria-hidden="true" />}
                    >
                      CSV
                    </Button>
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={() => void handleExportAudit("json")}
                      leftIcon={<Download className="h-3.5 w-3.5" aria-hidden="true" />}
                    >
                      JSON
                    </Button>
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={() => void handleExportAudit("markdown")}
                      leftIcon={<Download className="h-3.5 w-3.5" aria-hidden="true" />}
                    >
                      Markdown
                    </Button>
                  </div>
                }
              />
              <CardBody>
                <AuditTimeline entries={docAuditQuery.data ?? []} />
              </CardBody>
            </Card>
          ) : null}
        </div>
      )}

      <ConfirmDialog
        open={deleteConfirmOpen}
        onClose={() => setDeleteConfirmOpen(false)}
        onConfirm={() => deleteMutation.mutate()}
        title="Delete document?"
        description={`"${doc?.original_filename ?? ""}" will be soft-deleted. Audit records remain intact.`}
        confirmLabel="Delete Document"
        tone="danger"
        loading={deleteMutation.isPending}
      />
    </AppShell>
  );
}
