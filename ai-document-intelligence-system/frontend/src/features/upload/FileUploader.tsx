"use client";

import { useQueryClient } from "@tanstack/react-query";
import {
  AlertCircle,
  CheckCircle2,
  FileUp,
  RefreshCw,
  Trash2,
  UploadCloud,
} from "lucide-react";
import Link from "next/link";
import { useEffect, useMemo, useRef, useState, type DragEvent } from "react";

import {
  Button,
  Card,
  CardBody,
  CardHeader,
  StatusBadge,
} from "@/components/ui";
import { documentsApi } from "@/lib/api/endpoints";
import { ApiError } from "@/lib/apiClient";
import { formatBytes, formatDateTime, truncateId } from "@/lib/utils/format";
import { useToast } from "@/providers/toast-provider";
import type { DocumentUploadResponse, JobStatusResponse } from "@/types/api";

const ALLOWED_EXTENSIONS = new Set(["pdf", "png", "jpg", "jpeg", "tiff", "tif", "xlsx", "xls", "csv"]);
const MAX_BATCH_FILES = 20;
const TERMINAL_STATUSES = new Set(["completed", "needs_review", "failed", "cancelled"]);

function getExtension(filename: string): string {
  const parts = filename.toLowerCase().split(".");
  return parts.length > 1 ? parts[parts.length - 1] : "";
}

function createIdempotencyKey(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `upload-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

interface UploadedJobTrack {
  upload: DocumentUploadResponse;
  liveJob?: JobStatusResponse;
}

export function FileUploader() {
  const toast = useToast();
  const queryClient = useQueryClient();
  const inputRef = useRef<HTMLInputElement>(null);

  const [selectedFiles, setSelectedFiles] = useState<File[]>([]);
  const [dragging, setDragging] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [uploadProgress, setUploadProgress] = useState<number>(0);
  const [batchError, setBatchError] = useState<string | null>(null);
  const [trackedUploads, setTrackedUploads] = useState<UploadedJobTrack[]>([]);
  const idempotencyKeyRef = useRef<string>(createIdempotencyKey());
  const pollStartedAtRef = useRef<number>(0);

  const totalSelectedBytes = useMemo(
    () => selectedFiles.reduce((acc, file) => acc + file.size, 0),
    [selectedFiles]
  );

  function addCandidateFiles(incoming: FileList | File[]) {
    setBatchError(null);
    const incomingArray = Array.from(incoming);
    if (incomingArray.length === 0) return;

    const validToAdd: File[] = [];
    const rejectedNames: string[] = [];

    for (const file of incomingArray) {
      const ext = getExtension(file.name);
      if (!ALLOWED_EXTENSIONS.has(ext) || file.size <= 0) {
        rejectedNames.push(file.name);
        continue;
      }
      validToAdd.push(file);
    }

    if (rejectedNames.length > 0) {
      setBatchError(
        `Skipped unsupported or empty file(s): ${rejectedNames.join(", ")}. Supported: PDF, PNG, JPG/JPEG, TIFF, XLSX, XLS, CSV.`
      );
    }

    setSelectedFiles((prev) => {
      const existingKeys = new Set(prev.map((f) => `${f.name}:${f.size}`));
      const deduped = validToAdd.filter((f) => !existingKeys.has(`${f.name}:${f.size}`));
      const merged = [...prev, ...deduped];
      if (merged.length > MAX_BATCH_FILES) {
        setBatchError(
          `Maximum batch size is ${MAX_BATCH_FILES} files per upload. Kept first ${MAX_BATCH_FILES} files.`
        );
        return merged.slice(0, MAX_BATCH_FILES);
      }
      return merged;
    });
    idempotencyKeyRef.current = createIdempotencyKey();
  }

  function removeFile(index: number) {
    setSelectedFiles((prev) => prev.filter((_, idx) => idx !== index));
    idempotencyKeyRef.current = createIdempotencyKey();
  }

  function handleDrop(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    setDragging(false);
    if (event.dataTransfer.files?.length) {
      addCandidateFiles(event.dataTransfer.files);
    }
  }

  async function handleUploadBatch() {
    if (selectedFiles.length === 0) return;
    setBatchError(null);
    setUploading(true);
    setUploadProgress(0);

    try {
      const results = await documentsApi.upload(
        selectedFiles,
        idempotencyKeyRef.current,
        (percent) => setUploadProgress(percent)
      );

      pollStartedAtRef.current = Date.now();
      setTrackedUploads(results.map((upload) => ({ upload })));
      setSelectedFiles([]);
      idempotencyKeyRef.current = createIdempotencyKey();
      void queryClient.invalidateQueries({ queryKey: ["documents"] });
      void queryClient.invalidateQueries({ queryKey: ["jobs"] });

      const dedupCount = results.filter((r) => r.deduplicated).length;
      toast.success(
        `${results.length} file${results.length === 1 ? "" : "s"} queued`,
        dedupCount > 0
          ? `${dedupCount} matched existing content hashes and returned deduplicated records.`
          : "Background extraction workers are now processing your documents."
      );
    } catch (error) {
      if (error instanceof ApiError && error.status === 429) {
        const waitHint = error.retryAfter ? ` Try again in ~${error.retryAfter}s.` : "";
        setBatchError(`${error.message}${waitHint}`);
      } else {
        setBatchError(error instanceof Error ? error.message : "Upload failed.");
      }
      toast.error("Upload interrupted", error instanceof Error ? error.message : undefined);
    } finally {
      setUploading(false);
    }
  }

  const hasActivePollingTargets = trackedUploads.some((item) => {
    const currentStatus = item.liveJob?.status ?? item.upload.status;
    return !TERMINAL_STATUSES.has(currentStatus.toLowerCase());
  });

  useEffect(() => {
    if (!hasActivePollingTargets || trackedUploads.length === 0) {
      return;
    }

    let timeoutId: number | undefined;
    let cancelled = false;

    async function pollStatuses() {
      const updates = await Promise.all(
        trackedUploads.map(async (entry) => {
          const currentStatus = entry.liveJob?.status ?? entry.upload.status;
          if (TERMINAL_STATUSES.has(currentStatus.toLowerCase())) {
            return entry;
          }
          try {
            const liveJob = await documentsApi.getStatus(entry.upload.document_id);
            return { ...entry, liveJob };
          } catch {
            return entry;
          }
        })
      );

      if (cancelled) return;
      setTrackedUploads(updates);

      const stillPending = updates.some((item) => {
        const s = item.liveJob?.status ?? item.upload.status;
        return !TERMINAL_STATUSES.has(s.toLowerCase());
      });

      if (!stillPending) {
        void queryClient.invalidateQueries({ queryKey: ["documents"] });
        void queryClient.invalidateQueries({ queryKey: ["jobs"] });
        void queryClient.invalidateQueries({ queryKey: ["metrics"] });
        return;
      }

      const elapsedMs = Date.now() - pollStartedAtRef.current;
      const nextIntervalMs = elapsedMs < 30_000 ? 2500 : 6000;
      timeoutId = window.setTimeout(() => {
        void pollStatuses();
      }, nextIntervalMs);
    }

    timeoutId = window.setTimeout(() => {
      void pollStatuses();
    }, 2500);

    return () => {
      cancelled = true;
      if (timeoutId) window.clearTimeout(timeoutId);
    };
  }, [hasActivePollingTargets, queryClient, trackedUploads]);

  return (
    <div className="space-y-6">
      <Card>
        <CardHeader
          title="Ingest Financial Documents"
          description="Upload up to 20 PDF invoices, scanned receipts (PNG/JPG/TIFF), or ledgers (CSV/XLS/XLSX) per batch."
        />
        <CardBody className="space-y-5">
          {batchError ? (
            <div
              role="alert"
              className="flex items-start gap-2.5 rounded-[10px] border border-[#FECACA] bg-[#FEF2F2] p-3.5 text-sm text-[#991B1B]"
            >
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-[#DC2626]" aria-hidden="true" />
              <span>{batchError}</span>
            </div>
          ) : null}

          <div
            onDragOver={(e) => {
              e.preventDefault();
              setDragging(true);
            }}
            onDragLeave={() => setDragging(false)}
            onDrop={handleDrop}
            className={[
              "rounded-[12px] border-2 border-dashed px-6 py-10 text-center transition-colors",
              dragging
                ? "border-[#0F4C5C] bg-[#E6F4F1]/50"
                : "border-[#CBD5E1] bg-[#F8FAFC] hover:border-[#0F4C5C]/60",
            ].join(" ")}
          >
            <input
              ref={inputRef}
              type="file"
              multiple
              accept=".pdf,.png,.jpg,.jpeg,.tiff,.tif,.xlsx,.xls,.csv"
              className="sr-only"
              onChange={(e) => {
                if (e.target.files) {
                  addCandidateFiles(e.target.files);
                }
                e.target.value = "";
              }}
            />

            <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-full bg-[#E6F4F1] text-[#0F4C5C]">
              <UploadCloud className="h-6 w-6" aria-hidden="true" />
            </div>
            <p className="mt-3 text-base font-semibold text-[#0F172A]">
              Drag and drop documents here
            </p>
            <p className="mt-1 text-sm text-[#475569]">
              Accepted formats: PDF, PNG, JPEG, TIFF, CSV, XLS, XLSX · Max 20 files per batch
            </p>
            <div className="mt-4">
              <Button
                variant="secondary"
                size="md"
                onClick={() => inputRef.current?.click()}
                disabled={uploading}
                leftIcon={<FileUp className="h-4 w-4" aria-hidden="true" />}
              >
                Browse Files
              </Button>
            </div>
          </div>

          {selectedFiles.length > 0 ? (
            <div className="space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
                <p className="font-medium text-[#0F172A]">
                  Queued for upload ({selectedFiles.length} file
                  {selectedFiles.length === 1 ? "" : "s"} ·{" "}
                  <span className="tabular-nums">{formatBytes(totalSelectedBytes)}</span>)
                </p>
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => setSelectedFiles([])}
                  disabled={uploading}
                >
                  Clear queue
                </Button>
              </div>

              <ul className="divide-y divide-[#E2E8F0] rounded-[10px] border border-[#E2E8F0] bg-white">
                {selectedFiles.map((file, idx) => (
                  <li
                    key={`${file.name}-${file.size}`}
                    className="flex items-center justify-between gap-3 px-4 py-2.5 text-sm"
                  >
                    <div className="min-w-0">
                      <p className="font-medium text-[#0F172A] truncate">{file.name}</p>
                      <p className="text-xs text-[#64748B] tabular-nums">
                        {getExtension(file.name).toUpperCase()} · {formatBytes(file.size)}
                      </p>
                    </div>
                    <button
                      type="button"
                      disabled={uploading}
                      onClick={() => removeFile(idx)}
                      aria-label={`Remove ${file.name} from queue`}
                      className="inline-flex h-8 w-8 items-center justify-center rounded-lg text-[#64748B] hover:bg-[#FEF2F2] hover:text-[#DC2626] disabled:opacity-50 cursor-pointer"
                    >
                      <Trash2 className="h-4 w-4" aria-hidden="true" />
                    </button>
                  </li>
                ))}
              </ul>

              {uploading ? (
                <div className="space-y-1.5" aria-live="polite">
                  <div className="flex justify-between text-xs font-medium text-[#0F4C5C] tabular-nums">
                    <span>Uploading batch securely...</span>
                    <span>{uploadProgress}%</span>
                  </div>
                  <div className="h-2 w-full overflow-hidden rounded-full bg-[#E2E8F0]">
                    <div
                      className="h-full rounded-full bg-[#0F4C5C] transition-all duration-150"
                      style={{ width: `${uploadProgress}%` }}
                    />
                  </div>
                </div>
              ) : null}

              <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
                <p className="text-xs text-[#64748B] font-mono">
                  Idempotency Key: {truncateId(idempotencyKeyRef.current, 12)}…
                </p>
                <Button
                  variant="primary"
                  size="lg"
                  loading={uploading}
                  onClick={() => void handleUploadBatch()}
                  leftIcon={<UploadCloud className="h-4 w-4" aria-hidden="true" />}
                >
                  Upload & Start Processing
                </Button>
              </div>
            </div>
          ) : null}
        </CardBody>
      </Card>

      {trackedUploads.length > 0 ? (
        <Card>
          <CardHeader
            title="Live Processing Queue"
            description={
              hasActivePollingTargets
                ? "Automatically checking ingestion & extraction worker progress..."
                : "All uploaded documents have reached a resting status."
            }
            actions={
              hasActivePollingTargets ? (
                <span className="inline-flex items-center gap-1.5 text-xs font-medium text-[#0F4C5C]">
                  <RefreshCw className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                  Live Polling
                </span>
              ) : (
                <span className="inline-flex items-center gap-1.5 text-xs font-medium text-[#15803D]">
                  <CheckCircle2 className="h-4 w-4" aria-hidden="true" />
                  Queue Complete
                </span>
              )
            }
          />
          <CardBody className="space-y-3">
            {trackedUploads.map(({ upload, liveJob }) => {
              const effectiveStatus = liveJob?.status ?? upload.status;
              return (
                <div
                  key={`${upload.document_id}-${upload.job_id}`}
                  className="flex flex-wrap items-center justify-between gap-3 rounded-[10px] border border-[#E2E8F0] bg-[#F8FAFC] p-4"
                >
                  <div className="min-w-0 space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <Link
                        href={`/documents/${upload.document_id}`}
                        className="text-sm font-semibold text-[#0F4C5C] hover:underline break-all"
                      >
                        {upload.filename}
                      </Link>
                      {upload.deduplicated ? (
                        <span className="rounded-full bg-[#EFF6FF] px-2 py-0.5 text-[11px] font-medium text-[#0369A1]">
                          Deduplicated
                        </span>
                      ) : null}
                    </div>
                    <p className="text-xs text-[#475569]">
                      Format:{" "}
                      <span className="font-mono uppercase">{upload.detected_format}</span>
                      {upload.job_id ? (
                        <>
                          {" · "}Job{" "}
                          <span className="font-mono">{truncateId(upload.job_id, 10)}</span>
                        </>
                      ) : null}
                      {liveJob?.queue_name
                        ? ` (${liveJob.queue_name})`
                        : upload.queue_name
                          ? ` (${upload.queue_name})`
                          : ""}
                      {liveJob?.current_stage ? ` · ${liveJob.current_stage}` : ""}
                      {liveJob?.updated_at ? ` · Updated ${formatDateTime(liveJob.updated_at)}` : ""}
                    </p>
                    <p className="text-xs text-[#64748B] tabular-nums">
                      Size: {formatBytes(upload.file_size_bytes)} · SHA-256{" "}
                      <span className="font-mono">{truncateId(upload.sha256_hash, 12)}</span>
                      {liveJob ? ` · ${liveJob.progress_percent}% complete` : ""}
                    </p>
                    {liveJob?.error_message ? (
                      <p className="text-xs font-medium text-[#DC2626]">{liveJob.error_message}</p>
                    ) : null}
                  </div>

                  <div className="flex items-center gap-3">
                    <StatusBadge status={effectiveStatus} />
                    <Link
                      href={`/documents/${upload.document_id}`}
                      className="inline-flex min-h-9 items-center rounded-[8px] border border-[#E2E8F0] bg-white px-3 py-1.5 text-xs font-medium text-[#1E293B] hover:bg-[#F1F5F9]"
                    >
                      Inspect
                    </Link>
                  </div>
                </div>
              );
            })}
          </CardBody>
        </Card>
      ) : null}
    </div>
  );
}
