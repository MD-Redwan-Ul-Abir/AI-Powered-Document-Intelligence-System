"use client";

import { useQuery } from "@tanstack/react-query";
import { FileSearch, Search as SearchIcon, SlidersHorizontal, X } from "lucide-react";
import Link from "next/link";
import { useEffect, useState, type FormEvent } from "react";

import {
  Button,
  Card,
  CardBody,
  EmptyState,
  Input,
  PaginationControls,
  Select,
  Skeleton,
  StatusBadge,
} from "@/components/ui";
import { searchApi } from "@/lib/api/endpoints";
import { formatCurrency, formatPercent, isIsoDateValid } from "@/lib/utils/format";
import type { DocumentStatus, SearchMode } from "@/types/api";

const MODE_OPTIONS = [
  { value: "hybrid", label: "Hybrid (Keyword + Semantic)" },
  { value: "keyword", label: "Keyword Exact Match" },
  { value: "semantic", label: "Semantic Vector Meaning" },
];

const STATUS_OPTIONS = [
  { value: "completed", label: "Completed" },
  { value: "needs_review", label: "Needs Review" },
  { value: "processing", label: "Processing" },
  { value: "queued", label: "Queued" },
  { value: "failed", label: "Failed" },
];

export function SearchWorkspace() {
  const [queryInput, setQueryInput] = useState("");
  const [debouncedQuery, setDebouncedQuery] = useState("");
  const [mode, setMode] = useState<SearchMode>("hybrid");
  const [semanticWeight, setSemanticWeight] = useState(0.5);
  const [supplierName, setSupplierName] = useState("");
  const [status, setStatus] = useState<DocumentStatus | "">("");
  const [needsReview, setNeedsReview] = useState<"" | "true" | "false">("");
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");
  const [offset, setOffset] = useState(0);
  const [showFilters, setShowFilters] = useState(true);
  const limit = 15;

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedQuery(queryInput.trim());
      setOffset(0);
    }, 350);
    return () => window.clearTimeout(timer);
  }, [queryInput]);

  const dateFromError =
    dateFrom.trim() && !isIsoDateValid(dateFrom) ? "Use YYYY-MM-DD." : undefined;
  const dateToError =
    dateTo.trim() && !isIsoDateValid(dateTo)
      ? "Use YYYY-MM-DD."
      : dateFrom.trim() &&
          dateTo.trim() &&
          isIsoDateValid(dateFrom) &&
          isIsoDateValid(dateTo) &&
          dateTo < dateFrom
        ? "End date must be on or after start date."
        : undefined;

  const hasValidDates = !dateFromError && !dateToError;
  const effectiveWeight = mode === "semantic" ? 1 : mode === "keyword" ? 0 : semanticWeight;

  const searchQuery = useQuery({
    queryKey: [
      "hybrid-search",
      {
        query: debouncedQuery,
        mode,
        semanticWeight: effectiveWeight,
        supplierName: supplierName.trim(),
        status,
        needsReview,
        dateFrom: dateFrom.trim(),
        dateTo: dateTo.trim(),
        limit,
        offset,
      },
    ],
    queryFn: () =>
      searchApi.search({
        query: debouncedQuery,
        mode,
        semantic_weight: effectiveWeight,
        supplier_name: supplierName.trim() || null,
        status: status || null,
        needs_review: needsReview === "" ? null : needsReview === "true",
        date_from: dateFrom.trim() || null,
        date_to: dateTo.trim() || null,
        limit,
        offset,
      }),
    enabled: debouncedQuery.length > 0 && hasValidDates,
  });

  function handleFormSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setDebouncedQuery(queryInput.trim());
    setOffset(0);
  }

  const hits = searchQuery.data?.items ?? [];
  const totalHits = searchQuery.data?.total ?? 0;

  return (
    <div className="space-y-6">
      <Card>
        <CardBody className="space-y-4">
          <search aria-label="Search invoices and financial documents">
            <form onSubmit={handleFormSubmit} className="space-y-4" noValidate>
              <div className="flex flex-wrap items-end gap-3">
                <div className="flex-1 min-w-[240px]">
                  <Input
                    label="Search Invoices, Vendors, Line Items, or Clauses"
                    type="search"
                    placeholder="Try supplier name, invoice #INV-2026, software license, VAT..."
                    value={queryInput}
                    onChange={(e) => setQueryInput(e.target.value)}
                    rightElement={
                      queryInput ? (
                        <button
                          type="button"
                          onClick={() => {
                            setQueryInput("");
                            setDebouncedQuery("");
                          }}
                          aria-label="Clear search query"
                          className="inline-flex h-8 w-8 items-center justify-center rounded-md text-[#64748B] hover:bg-[#F1F5F9] cursor-pointer"
                        >
                          <X className="h-4 w-4" aria-hidden="true" />
                        </button>
                      ) : undefined
                    }
                  />
                </div>

                <Button
                  type="submit"
                  variant="primary"
                  size="md"
                  loading={searchQuery.isFetching}
                  leftIcon={<SearchIcon className="h-4 w-4" aria-hidden="true" />}
                >
                  Search
                </Button>

                <Button
                  type="button"
                  variant="outline"
                  size="md"
                  aria-expanded={showFilters}
                  onClick={() => setShowFilters((prev) => !prev)}
                  leftIcon={<SlidersHorizontal className="h-4 w-4" aria-hidden="true" />}
                >
                  Filters
                </Button>
              </div>

              {showFilters ? (
                <div className="grid gap-4 border-t border-[#E2E8F0] pt-4 sm:grid-cols-2 lg:grid-cols-3">
                  <Select
                    label="Retrieval Mode"
                    value={mode}
                    options={MODE_OPTIONS}
                    onChange={(e) => {
                      setMode(e.target.value as SearchMode);
                      setOffset(0);
                    }}
                  />

                  <div className="space-y-1.5">
                    <div className="flex items-center justify-between text-sm font-medium text-[#1E293B]">
                      <label htmlFor="semantic-weight-slider">Semantic Weight</label>
                      <span className="font-mono text-xs text-[#0F4C5C] tabular-nums">
                        {effectiveWeight.toFixed(2)}
                      </span>
                    </div>
                    <input
                      id="semantic-weight-slider"
                      type="range"
                      min={0}
                      max={1}
                      step={0.05}
                      disabled={mode !== "hybrid"}
                      value={effectiveWeight}
                      onChange={(e) => {
                        setSemanticWeight(Number(e.target.value));
                        setOffset(0);
                      }}
                      className="h-11 w-full accent-[#0F4C5C] disabled:opacity-50 cursor-pointer"
                    />
                  </div>

                  <Input
                    label="Supplier Name"
                    placeholder="Optional exact/partial vendor"
                    value={supplierName}
                    onChange={(e) => {
                      setSupplierName(e.target.value);
                      setOffset(0);
                    }}
                  />

                  <Select
                    label="Document Status"
                    value={status}
                    placeholder="All statuses"
                    options={STATUS_OPTIONS}
                    onChange={(e) => {
                      setStatus(e.target.value as DocumentStatus | "");
                      setOffset(0);
                    }}
                  />

                  <Select
                    label="Manual Review"
                    value={needsReview}
                    placeholder="Any review status"
                    options={[
                      { value: "true", label: "Needs review only" },
                      { value: "false", label: "Clear / reviewed only" },
                    ]}
                    onChange={(e) => {
                      setNeedsReview(e.target.value as "" | "true" | "false");
                      setOffset(0);
                    }}
                  />

                  <div className="grid grid-cols-2 gap-3">
                    <Input
                      label="Date From"
                      placeholder="YYYY-MM-DD"
                      value={dateFrom}
                      error={dateFromError}
                      onChange={(e) => {
                        setDateFrom(e.target.value);
                        setOffset(0);
                      }}
                    />
                    <Input
                      label="Date To"
                      placeholder="YYYY-MM-DD"
                      value={dateTo}
                      error={dateToError}
                      onChange={(e) => {
                        setDateTo(e.target.value);
                        setOffset(0);
                      }}
                    />
                  </div>
                </div>
              ) : null}
            </form>
          </search>
        </CardBody>
      </Card>

      {!debouncedQuery ? (
        <EmptyState
          icon={<FileSearch className="h-6 w-6" />}
          title="Search your financial knowledge base"
          description="Type a keyword, supplier, invoice number, or descriptive phrase above to run a hybrid PostgreSQL + pgvector search."
        />
      ) : searchQuery.isLoading ? (
        <div className="space-y-3">
          <Skeleton className="h-28 w-full" />
          <Skeleton className="h-28 w-full" />
          <Skeleton className="h-28 w-full" />
        </div>
      ) : searchQuery.isError ? (
        <EmptyState
          title="Search failed"
          description={
            searchQuery.error instanceof Error
              ? searchQuery.error.message
              : "Could not complete search query."
          }
        />
      ) : hits.length === 0 ? (
        <EmptyState
          icon={<SearchIcon className="h-6 w-6" />}
          title={`No matches for "${debouncedQuery}"`}
          description="Try broadening filters, adjusting semantic weight, or switching between hybrid and keyword mode."
        />
      ) : (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2 text-sm text-[#475569]">
            <p>
              Found <strong className="text-[#0F172A] tabular-nums">{totalHits}</strong> matching{" "}
              {totalHits === 1 ? "document" : "documents"} ({searchQuery.data?.mode} mode)
            </p>
          </div>

          <div className="space-y-3">
            {hits.map((hit, idx) => (
              <Card key={`${hit.document_id}-${idx}`} className="p-5">
                <div className="flex flex-wrap items-start justify-between gap-4">
                  <div className="min-w-0 flex-1 space-y-1.5">
                    <div className="flex flex-wrap items-center gap-2.5">
                      <Link
                        href={`/documents/${hit.document_id}`}
                        className="text-base font-semibold text-[#0F4C5C] hover:underline break-all"
                      >
                        {hit.filename}
                      </Link>
                      <span className="rounded bg-[#F1F5F9] px-2 py-0.5 text-[11px] font-mono uppercase text-[#334155]">
                        {hit.detected_format}
                      </span>
                      <StatusBadge status={hit.status} />
                      {hit.needs_manual_review ? <StatusBadge status="needs_review" /> : null}
                    </div>

                    <p className="text-xs text-[#475569]">
                      Supplier:{" "}
                      <span className="font-medium text-[#0F172A]">
                        {hit.supplier_name || "Unknown"}
                      </span>
                      {" · "}
                      Invoice #:{" "}
                      <span className="font-mono text-[#0F172A]">
                        {hit.invoice_number || "—"}
                      </span>
                      {hit.invoice_date ? ` · ${hit.invoice_date}` : ""}
                    </p>

                    {hit.snippet ? (
                      <p className="text-sm text-[#334155] leading-relaxed">{hit.snippet}</p>
                    ) : null}

                    <div className="flex flex-wrap gap-2 pt-1 text-[11px] font-mono text-[#64748B] tabular-nums">
                      <span className="rounded bg-[#E6F4F1] px-2 py-0.5 text-[#0F4C5C] font-semibold">
                        Combined {formatPercent(hit.combined_score)}
                      </span>
                      <span className="rounded bg-[#F1F5F9] px-2 py-0.5">
                        Keyword {formatPercent(hit.keyword_score)}
                      </span>
                      <span className="rounded bg-[#F1F5F9] px-2 py-0.5">
                        Semantic {formatPercent(hit.semantic_score)}
                      </span>
                    </div>
                  </div>

                  <div className="text-right shrink-0 space-y-2">
                    <p className="text-lg font-bold text-[#0F172A] tabular-nums">
                      {formatCurrency(hit.total)}
                    </p>
                    <Link
                      href={`/documents/${hit.document_id}`}
                      className="inline-flex min-h-9 items-center rounded-[8px] border border-[#E2E8F0] bg-white px-3 py-1.5 text-xs font-medium text-[#1E293B] hover:bg-[#F1F5F9]"
                    >
                      Open Inspector
                    </Link>
                  </div>
                </div>
              </Card>
            ))}
          </div>

          <PaginationControls
            total={totalHits}
            limit={limit}
            offset={offset}
            onOffsetChange={setOffset}
          />
        </div>
      )}
    </div>
  );
}
