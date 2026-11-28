"use client";

import { useQuery } from "@tanstack/react-query";
import {
  Activity,
  AlertTriangle,
  CheckCircle2,
  FileSearch,
  FileText,
  GitCompareArrows,
  Server,
  UploadCloud,
} from "lucide-react";
import Link from "next/link";

import { AppShell } from "@/components/layout/AppShell";
import {
  Card,
  CardBody,
  CardHeader,
  EmptyState,
  ResponsiveTable,
  Skeleton,
  StatusBadge,
  type TableColumn,
} from "@/components/ui";
import { documentsApi, healthApi, jobsApi } from "@/lib/api/endpoints";
import { formatBytes, formatDateTime, formatNumber } from "@/lib/utils/format";
import { useAuth } from "@/providers/auth-provider";
import type { DocumentSummaryResponse } from "@/types/api";

function MetricCard({
  label,
  value,
  subtext,
  icon: Icon,
  tone = "teal",
  loading = false,
}: {
  label: string;
  value: string | number;
  subtext: string;
  icon: typeof FileText;
  tone?: "teal" | "warning" | "danger" | "info";
  loading?: boolean;
}) {
  const toneStyles: Record<typeof tone, string> = {
    teal: "bg-[#E6F4F1] text-[#0F4C5C]",
    warning: "bg-[#FFFBEB] text-[#B45309]",
    danger: "bg-[#FEF2F2] text-[#DC2626]",
    info: "bg-[#EFF6FF] text-[#0369A1]",
  };

  return (
    <Card className="p-5">
      <div className="flex items-start justify-between gap-3">
        <div className="space-y-1">
          <p className="text-xs font-medium uppercase tracking-wide text-[#64748B]">{label}</p>
          {loading ? (
            <Skeleton className="h-8 w-20 mt-1" />
          ) : (
            <p className="text-2xl font-bold tracking-tight text-[#0F172A] tabular-nums">{value}</p>
          )}
          <p className="text-xs text-[#475569]">{subtext}</p>
        </div>
        <div className={`flex h-10 w-10 shrink-0 items-center justify-center rounded-[10px] ${toneStyles[tone]}`}>
          <Icon className="h-5 w-5" aria-hidden="true" />
        </div>
      </div>
    </Card>
  );
}

export function DashboardOverview() {
  const { hasRole, isAuthenticated } = useAuth();
  const isReviewer = hasRole("reviewer");
  const isOperator = hasRole("operator");

  const metricsQuery = useQuery({
    queryKey: ["metrics", "summary"],
    queryFn: () => healthApi.metricsSummary(),
    enabled: isAuthenticated && isReviewer,
  });

  const readinessQuery = useQuery({
    queryKey: ["health", "ready", isReviewer],
    queryFn: () => healthApi.ready(isReviewer),
    enabled: isAuthenticated,
  });

  const recentDocsQuery = useQuery({
    queryKey: ["documents", "recent", { limit: 8 }],
    queryFn: () => documentsApi.list({ limit: 8, offset: 0 }),
    enabled: isAuthenticated,
  });

  const recentJobsQuery = useQuery({
    queryKey: ["jobs", "recent", { limit: 6 }],
    queryFn: () => jobsApi.list({ limit: 6, offset: 0 }),
    enabled: isAuthenticated,
  });

  const metrics = metricsQuery.data;
  const recentDocs = recentDocsQuery.data?.items ?? [];
  const totalDocs = metrics?.total_documents ?? recentDocsQuery.data?.total ?? 0;
  const totalJobs = metrics?.total_jobs ?? recentJobsQuery.data?.total ?? 0;
  const needsReviewDocs =
    metrics?.pending_review_extractions ??
    recentDocs.filter((doc) => doc.status === "needs_review").length;
  const unresolvedRecon = metrics?.unresolved_reconciliations ?? 0;

  const docColumns: Array<TableColumn<DocumentSummaryResponse>> = [
    {
      key: "filename",
      label: "Document",
      render: (row) => (
        <Link
          href={`/documents/${row.id}`}
          className="font-medium text-[#0F4C5C] hover:underline break-all"
        >
          {row.original_filename}
        </Link>
      ),
    },
    {
      key: "format",
      label: "Format",
      render: (row) => (
        <span className="inline-flex rounded-md bg-[#F1F5F9] px-2 py-0.5 text-xs font-mono uppercase text-[#334155]">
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
      label: "Size",
      align: "right",
      numeric: true,
      render: (row) => formatBytes(row.file_size_bytes),
    },
    {
      key: "created_at",
      label: "Uploaded",
      render: (row) => (
        <span className="text-xs text-[#475569]">{formatDateTime(row.created_at)}</span>
      ),
    },
  ];

  const checksEntries = Object.entries(readinessQuery.data?.checks ?? {});

  return (
    <AppShell
      title="Financial Document Overview"
      description="Live ingestion health, extraction review workload, and reconciliation posture."
      actions={
        isOperator ? (
          <Link
            href="/upload"
            className="inline-flex min-h-10 items-center gap-2 rounded-[10px] bg-[#0F4C5C] px-4 py-2 text-sm font-medium text-white hover:bg-[#0B3945] transition-colors"
          >
            <UploadCloud className="h-4 w-4" aria-hidden="true" />
            Upload Batch
          </Link>
        ) : undefined
      }
    >
      <div className="space-y-6">
        {/* KPI Row */}
        <section aria-label="Workspace metrics" className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
          <MetricCard
            label="Total Documents"
            value={formatNumber(totalDocs, 0)}
            subtext="Scoped to your tenant & permissions"
            icon={FileText}
            tone="teal"
            loading={isReviewer ? metricsQuery.isLoading : recentDocsQuery.isLoading}
          />
          <MetricCard
            label={isReviewer ? "Pending Extraction Reviews" : "Visible Review Queue"}
            value={formatNumber(needsReviewDocs, 0)}
            subtext={
              isReviewer ? "Invoices flagged for manual verification" : "In latest uploaded documents"
            }
            icon={AlertTriangle}
            tone="warning"
            loading={isReviewer ? metricsQuery.isLoading : recentDocsQuery.isLoading}
          />
          <MetricCard
            label="Processing Jobs"
            value={formatNumber(totalJobs, 0)}
            subtext="Async OCR, LLM, & ledger ingestion jobs"
            icon={Activity}
            tone="info"
            loading={isReviewer ? metricsQuery.isLoading : recentJobsQuery.isLoading}
          />
          {isReviewer ? (
            <MetricCard
              label="Unresolved Discrepancies"
              value={formatNumber(unresolvedRecon, 0)}
              subtext="Cross-document mismatches awaiting review"
              icon={GitCompareArrows}
              tone="danger"
              loading={metricsQuery.isLoading}
            />
          ) : (
            <MetricCard
              label="System Readiness"
              value={readinessQuery.data?.status === "healthy" ? "Operational" : "Checking"}
              subtext={readinessQuery.data?.version ? `API v${readinessQuery.data.version}` : "Live API status"}
              icon={CheckCircle2}
              tone="teal"
              loading={readinessQuery.isLoading}
            />
          )}
        </section>

        {/* System Health & Quick Actions */}
        <div className="grid gap-6 lg:grid-cols-3">
          <Card className="lg:col-span-2">
            <CardHeader
              title="Recent Documents"
              description="Latest uploaded invoices, receipts, images, and ledger spreadsheets."
              actions={
                <Link
                  href="/documents"
                  className="text-sm font-medium text-[#0F4C5C] hover:underline"
                >
                  View all documents →
                </Link>
              }
            />
            <CardBody className="p-0">
              <ResponsiveTable
                caption="Recent documents in workspace"
                columns={docColumns}
                data={recentDocs}
                rowKey={(row) => row.id}
                loading={recentDocsQuery.isLoading}
                className="border-0 rounded-none"
                emptyState={
                  <div className="p-6">
                    <EmptyState
                      icon={<FileText className="h-6 w-6" />}
                      title="No documents uploaded yet"
                      description="Upload PDF invoices, scanned receipts, or CSV/XLSX spreadsheets to begin structured extraction."
                      action={
                        isOperator ? (
                          <Link
                            href="/upload"
                            className="inline-flex min-h-10 items-center gap-2 rounded-[10px] bg-[#0F4C5C] px-4 py-2 text-sm font-medium text-white hover:bg-[#0B3945]"
                          >
                            <UploadCloud className="h-4 w-4" aria-hidden="true" />
                            Upload Documents
                          </Link>
                        ) : undefined
                      }
                    />
                  </div>
                }
              />
            </CardBody>
          </Card>

          <div className="space-y-6">
            <Card>
              <CardHeader
                title="Infrastructure Readiness"
                description={
                  isReviewer
                    ? "Database, broker, and worker telemetry"
                    : "Core database & Redis status"
                }
                actions={
                  readinessQuery.data?.status ? (
                    <StatusBadge status={readinessQuery.data.status} />
                  ) : null
                }
              />
              <CardBody className="space-y-3">
                {readinessQuery.isLoading ? (
                  <div className="space-y-2.5">
                    <Skeleton className="h-10 w-full" />
                    <Skeleton className="h-10 w-full" />
                    <Skeleton className="h-10 w-full" />
                  </div>
                ) : checksEntries.length === 0 ? (
                  <p className="text-sm text-[#475569]">
                    Readiness probe unavailable. Verify backend connectivity.
                  </p>
                ) : (
                  <ul className="space-y-2.5">
                    {checksEntries.map(([name, check]) => (
                      <li
                        key={name}
                        className="flex items-center justify-between gap-3 rounded-[10px] border border-[#E2E8F0] bg-[#F8FAFC] px-3.5 py-2.5"
                      >
                        <div className="min-w-0">
                          <p className="text-sm font-medium text-[#0F172A] capitalize">
                            {name.replace(/_/g, " ")}
                          </p>
                          {check.detail ? (
                            <p className="text-xs text-[#64748B] truncate">{check.detail}</p>
                          ) : null}
                        </div>
                        <StatusBadge status={check.status} />
                      </li>
                    ))}
                  </ul>
                )}
              </CardBody>
            </Card>

            <Card>
              <CardHeader title="Quick Workflows" />
              <CardBody className="space-y-2.5">
                {isOperator ? (
                  <Link
                    href="/upload"
                    className="flex items-center gap-3 rounded-[10px] border border-[#E2E8F0] p-3 hover:border-[#0F4C5C]/40 hover:bg-[#F8FAFC] transition-colors"
                  >
                    <UploadCloud className="h-5 w-5 text-[#0F4C5C]" aria-hidden="true" />
                    <div>
                      <p className="text-sm font-semibold text-[#0F172A]">Upload Financial Batch</p>
                      <p className="text-xs text-[#475569]">PDF, scanned images, CSV, or XLSX</p>
                    </div>
                  </Link>
                ) : null}

                <Link
                  href="/search"
                  className="flex items-center gap-3 rounded-[10px] border border-[#E2E8F0] p-3 hover:border-[#0F4C5C]/40 hover:bg-[#F8FAFC] transition-colors"
                >
                  <FileSearch className="h-5 w-5 text-[#0F4C5C]" aria-hidden="true" />
                  <div>
                    <p className="text-sm font-semibold text-[#0F172A]">Hybrid Document Search</p>
                    <p className="text-xs text-[#475569]">Keyword + pgvector semantic lookup</p>
                  </div>
                </Link>

                {isReviewer ? (
                  <Link
                    href="/reconciliation"
                    className="flex items-center gap-3 rounded-[10px] border border-[#E2E8F0] p-3 hover:border-[#0F4C5C]/40 hover:bg-[#F8FAFC] transition-colors"
                  >
                    <Server className="h-5 w-5 text-[#0F4C5C]" aria-hidden="true" />
                    <div>
                      <p className="text-sm font-semibold text-[#0F172A]">Run Reconciliation</p>
                      <p className="text-xs text-[#475569]">PDF-to-PDF & PDF-to-ledger cross-checks</p>
                    </div>
                  </Link>
                ) : null}
              </CardBody>
            </Card>
          </div>
        </div>
      </div>
    </AppShell>
  );
}
