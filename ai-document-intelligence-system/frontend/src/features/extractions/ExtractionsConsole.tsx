"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, Edit3, FileSpreadsheet } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";

import {
  Button,
  Card,
  CardBody,
  Drawer,
  EmptyState,
  Input,
  PaginationControls,
  ResponsiveTable,
  Select,
  StatusBadge,
  type TableColumn,
} from "@/components/ui";
import { InvoiceEditorForm } from "@/features/documents/InvoiceEditorForm";
import { ValidationAlerts } from "@/features/documents/ValidationAlerts";
import { extractionsApi } from "@/lib/api/endpoints";
import { formatCurrency, formatDateShort } from "@/lib/utils/format";
import { useAuth } from "@/providers/auth-provider";
import { useToast } from "@/providers/toast-provider";
import type { ExportFormat, ExtractionResponse, ManualCorrectionRequest } from "@/types/api";

export function ExtractionsConsole() {
  const router = useRouter();
  const { hasRole } = useAuth();
  const isReviewer = hasRole("reviewer");
  const queryClient = useQueryClient();
  const toast = useToast();

  const [validFilter, setValidFilter] = useState<"" | "true" | "false">("");
  const [reviewFilter, setReviewFilter] = useState<"" | "true" | "false">("");
  const [supplierFilter, setSupplierFilter] = useState("");
  const [invoiceFilter, setInvoiceFilter] = useState("");
  const [offset, setOffset] = useState(0);
  const [selectedExtraction, setSelectedExtraction] = useState<ExtractionResponse | null>(null);
  const limit = 20;

  const isValidParam = validFilter === "" ? undefined : validFilter === "true";
  const needsReviewParam = reviewFilter === "" ? undefined : reviewFilter === "true";

  const query = useQuery({
    queryKey: [
      "extractions",
      {
        is_valid: isValidParam,
        needs_manual_review: needsReviewParam,
        supplier_name: supplierFilter.trim(),
        invoice_number: invoiceFilter.trim(),
        limit,
        offset,
      },
    ],
    queryFn: () =>
      extractionsApi.list({
        is_valid: isValidParam,
        needs_manual_review: needsReviewParam,
        supplier_name: supplierFilter.trim() || undefined,
        invoice_number: invoiceFilter.trim() || undefined,
        limit,
        offset,
      }),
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
        queryClient.invalidateQueries({ queryKey: ["extractions"] }),
        queryClient.invalidateQueries({ queryKey: ["document", updated.document_id] }),
        queryClient.invalidateQueries({ queryKey: ["documents"] }),
        queryClient.invalidateQueries({ queryKey: ["metrics"] }),
      ]);
      await queryClient.refetchQueries({ queryKey: ["extractions"], type: "active" });
      router.refresh();

      if (updated.is_valid && !updated.needs_manual_review) {
        setSelectedExtraction(null);
        toast.success("Extraction saved & valid", `Saved revision v${updated.version}.`);
      } else {
        setSelectedExtraction(updated);
        toast.warning(
          `Saved revision v${updated.version}`,
          "Validation issues remain — review highlighted alerts in the form."
        );
      }
    },
  });

  async function handleExport(format: ExportFormat) {
    try {
      const filename = await extractionsApi.export({
        format,
        is_valid: isValidParam,
        needs_manual_review: needsReviewParam,
        supplier_name: supplierFilter.trim() || undefined,
        invoice_number: invoiceFilter.trim() || undefined,
      });
      toast.success("Export downloaded", filename);
    } catch (error) {
      toast.error("Export failed", error instanceof Error ? error.message : undefined);
    }
  }

  const columns: Array<TableColumn<ExtractionResponse>> = [
    {
      key: "invoice_number",
      label: "Invoice #",
      render: (row) => (
        <Link
          href={`/documents/${row.document_id}`}
          className="font-semibold text-[#0F4C5C] hover:underline"
        >
          {row.invoice_number || "Unnumbered"}
        </Link>
      ),
    },
    {
      key: "supplier",
      label: "Supplier",
      render: (row) => row.supplier_name || "—",
    },
    {
      key: "date",
      label: "Invoice Date",
      render: (row) => (
        <span className="text-xs text-[#475569]">{formatDateShort(row.invoice_date)}</span>
      ),
    },
    {
      key: "total",
      label: "Total",
      align: "right",
      numeric: true,
      render: (row) => formatCurrency(row.total, row.currency),
    },
    {
      key: "version",
      label: "Revision",
      align: "right",
      numeric: true,
      render: (row) => (
        <span className="font-mono text-xs text-[#475569]">
          v{row.version}{row.is_manually_corrected ? " · edited" : ""}
        </span>
      ),
    },
    {
      key: "validation",
      label: "Validation",
      render: (row) => (
        <div className="flex flex-wrap gap-1.5">
          <StatusBadge status={row.is_valid ? "valid" : "invalid"} />
          {row.needs_manual_review ? <StatusBadge status="needs_review" /> : null}
        </div>
      ),
    },
    {
      key: "actions",
      label: "Actions",
      align: "right",
      render: (row) => (
        <div className="inline-flex items-center gap-2">
          <Button
            variant="outline"
            size="sm"
            onClick={() => setSelectedExtraction(row)}
            leftIcon={<Edit3 className="h-3.5 w-3.5" aria-hidden="true" />}
          >
            {isReviewer ? "Review" : "View"}
          </Button>
        </div>
      ),
    },
  ];

  const items = query.data?.items ?? [];
  const total = query.data?.total ?? 0;

  return (
    <div className="space-y-6">
      <Card>
        <CardBody className="space-y-4">
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <Input
              label="Supplier Name"
              placeholder="Filter by vendor"
              value={supplierFilter}
              onChange={(e) => {
                setSupplierFilter(e.target.value);
                setOffset(0);
              }}
            />
            <Input
              label="Invoice Number"
              placeholder="Filter by invoice #"
              value={invoiceFilter}
              onChange={(e) => {
                setInvoiceFilter(e.target.value);
                setOffset(0);
              }}
            />
            <Select
              label="Validity"
              value={validFilter}
              placeholder="All validity states"
              options={[
                { value: "true", label: "Valid only" },
                { value: "false", label: "Invalid only" },
              ]}
              onChange={(e) => {
                setValidFilter(e.target.value as "" | "true" | "false");
                setOffset(0);
              }}
            />
            <Select
              label="Manual Review"
              value={reviewFilter}
              placeholder="All review states"
              options={[
                { value: "true", label: "Needs manual review" },
                { value: "false", label: "Reviewed / clear" },
              ]}
              onChange={(e) => {
                setReviewFilter(e.target.value as "" | "true" | "false");
                setOffset(0);
              }}
            />
          </div>

          {isReviewer ? (
            <div className="flex flex-wrap items-center justify-end gap-2 border-t border-[#E2E8F0] pt-3">
              <span className="text-xs text-[#64748B] mr-auto">
                Exports preserve active filters above
              </span>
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
          ) : null}
        </CardBody>
      </Card>

      <ResponsiveTable
        caption="Extracted invoice and ledger records"
        columns={columns}
        data={items}
        rowKey={(row) => row.id}
        loading={query.isLoading}
        emptyState={
          <EmptyState
            icon={<FileSpreadsheet className="h-6 w-6" />}
            title="No extractions found"
            description="Adjust search filters or upload financial documents first."
          />
        }
      />

      <PaginationControls
        total={total}
        limit={limit}
        offset={offset}
        onOffsetChange={setOffset}
      />

      <Drawer
        open={Boolean(selectedExtraction)}
        onClose={() => setSelectedExtraction(null)}
        title={
          selectedExtraction?.invoice_number
            ? `Invoice ${selectedExtraction.invoice_number}`
            : "Extraction Record"
        }
        description={selectedExtraction?.supplier_name || "Structured financial record"}
        widthClassName="w-[min(96vw,44rem)]"
        footer={
          selectedExtraction ? (
            <Link
              href={`/documents/${selectedExtraction.document_id}`}
              className="text-xs font-semibold text-[#0F4C5C] hover:underline mr-auto"
            >
              Open full document audit inspector →
            </Link>
          ) : undefined
        }
      >
        {selectedExtraction ? (
          <div className="space-y-5">
            <ValidationAlerts
              isValid={selectedExtraction.is_valid}
              needsManualReview={selectedExtraction.needs_manual_review}
              issues={selectedExtraction.validation_issues ?? []}
              uncertainFields={selectedExtraction.uncertain_fields ?? []}
            />
            <InvoiceEditorForm
              extraction={selectedExtraction}
              canEdit={isReviewer}
              saving={correctMutation.isPending}
              onReloadLatest={() => query.refetch()}
              onSave={async (payload) => {
                return await correctMutation.mutateAsync({
                  extractionId: selectedExtraction.id,
                  payload,
                });
              }}
            />
          </div>
        ) : null}
      </Drawer>
    </div>
  );
}
