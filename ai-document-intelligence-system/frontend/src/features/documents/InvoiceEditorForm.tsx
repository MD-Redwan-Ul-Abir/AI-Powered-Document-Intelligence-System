"use client";

import { AlertTriangle, CheckCircle2, Lock, Plus, RefreshCw, Save, Trash2 } from "lucide-react";
import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";

import { Button, Input, Textarea } from "@/components/ui";
import { ApiError } from "@/lib/apiClient";
import { formatCurrency, isIsoDateValid, parseOptionalNumber } from "@/lib/utils/format";
import type {
  ExtractionResponse,
  LineItemCorrectionInput,
  LineItemResponse,
  ManualCorrectionRequest,
} from "@/types/api";

interface EditableLineItem {
  description: string;
  quantity: string;
  unit_price: string;
  amount: string;
}

function toEditableLines(items: LineItemResponse[]): EditableLineItem[] {
  return (items ?? []).map((item) => ({
    description: item.description ?? "",
    quantity: item.quantity === null || item.quantity === undefined ? "" : String(item.quantity),
    unit_price:
      item.unit_price === null || item.unit_price === undefined ? "" : String(item.unit_price),
    amount: item.amount === null || item.amount === undefined ? "" : String(item.amount),
  }));
}

export function InvoiceEditorForm({
  extraction,
  canEdit,
  saving = false,
  onSave,
  onReloadLatest,
}: {
  extraction: ExtractionResponse;
  canEdit: boolean;
  saving?: boolean;
  onSave: (payload: ManualCorrectionRequest) => Promise<ExtractionResponse | void>;
  onReloadLatest?: () => Promise<unknown>;
}) {
  const topBannerRef = useRef<HTMLDivElement>(null);
  const [invoiceNumber, setInvoiceNumber] = useState(extraction.invoice_number ?? "");
  const [invoiceDate, setInvoiceDate] = useState(extraction.invoice_date ?? "");
  const [supplierName, setSupplierName] = useState(extraction.supplier_name ?? "");
  const [customerName, setCustomerName] = useState(extraction.customer_name ?? "");
  const [currency, setCurrency] = useState(extraction.currency ?? "USD");
  const [subtotal, setSubtotal] = useState(
    extraction.subtotal === null || extraction.subtotal === undefined ? "" : String(extraction.subtotal)
  );
  const [tax, setTax] = useState(
    extraction.tax === null || extraction.tax === undefined ? "" : String(extraction.tax)
  );
  const [total, setTotal] = useState(
    extraction.total === null || extraction.total === undefined ? "" : String(extraction.total)
  );
  const [lineItems, setLineItems] = useState<EditableLineItem[]>(() =>
    toEditableLines(extraction.line_items ?? [])
  );
  const [resolutionNote, setResolutionNote] = useState("");
  const [reconcileAfterSave, setReconcileAfterSave] = useState(false);

  const [conflictError, setConflictError] = useState<string | null>(null);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [saveNotice, setSaveNotice] = useState<{
    version: number;
    isValid: boolean;
    issueMessage?: string;
  } | null>(null);
  const [dateError, setDateError] = useState<string | undefined>(undefined);

  useEffect(() => {
    setSaveNotice(null);
  }, [extraction.id]);

  useEffect(() => {
    setInvoiceNumber(extraction.invoice_number ?? "");
    setInvoiceDate(extraction.invoice_date ?? "");
    setSupplierName(extraction.supplier_name ?? "");
    setCustomerName(extraction.customer_name ?? "");
    setCurrency(extraction.currency ?? "USD");
    setSubtotal(
      extraction.subtotal === null || extraction.subtotal === undefined
        ? ""
        : String(extraction.subtotal)
    );
    setTax(extraction.tax === null || extraction.tax === undefined ? "" : String(extraction.tax));
    setTotal(
      extraction.total === null || extraction.total === undefined ? "" : String(extraction.total)
    );
    setLineItems(toEditableLines(extraction.line_items ?? []));
    setResolutionNote("");
    setConflictError(null);
    setSubmitError(null);
    setDateError(undefined);
  }, [extraction]);

  const numericCheck = useMemo(() => {
    const sub = parseOptionalNumber(subtotal) ?? 0;
    const t = parseOptionalNumber(tax) ?? 0;
    const tot = parseOptionalNumber(total) ?? 0;
    const lineSum = lineItems.reduce(
      (sum, row) => sum + (parseOptionalNumber(row.amount) ?? 0),
      0
    );
    return {
      expectedTotal: Number((sub + t).toFixed(2)),
      actualTotal: Number(tot.toFixed(2)),
      lineSum: Number(lineSum.toFixed(2)),
      subtotalMatchesLines:
        lineItems.length === 0 || Math.abs(lineSum - sub) < 0.02,
      totalMatchesSum: Math.abs(sub + t - tot) < 0.02,
    };
  }, [lineItems, subtotal, tax, total]);

  function addLineItem() {
    setLineItems((prev) => [
      ...prev,
      { description: "", quantity: "1", unit_price: "0.00", amount: "0.00" },
    ]);
  }

  function updateLineItem(index: number, patch: Partial<EditableLineItem>) {
    setLineItems((prev) =>
      prev.map((row, idx) => (idx === index ? { ...row, ...patch } : row))
    );
  }

  function removeLineItem(index: number) {
    setLineItems((prev) => prev.filter((_, idx) => idx !== index));
  }

  function handleAutoComputeAmounts() {
    const lineSum = lineItems.reduce(
      (sum, row) => sum + (parseOptionalNumber(row.amount) ?? 0),
      0
    );
    const nextSub = lineItems.length > 0 ? lineSum : (parseOptionalNumber(subtotal) ?? 0);
    const currentTax = parseOptionalNumber(tax) ?? 0;
    if (lineItems.length > 0) {
      setSubtotal(nextSub.toFixed(2));
    }
    setTotal((nextSub + currentTax).toFixed(2));
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!canEdit) return;

    setConflictError(null);
    setSubmitError(null);

    if (invoiceDate.trim() && !isIsoDateValid(invoiceDate)) {
      setDateError("Use YYYY-MM-DD format (for example, 2026-11-28).");
      return;
    }
    setDateError(undefined);

    const normalizedItems: LineItemCorrectionInput[] = lineItems
      .filter((row) => row.description.trim() || row.amount.trim())
      .map((row) => ({
        description: row.description.trim() || "Line Item",
        quantity: parseOptionalNumber(row.quantity),
        unit_price: parseOptionalNumber(row.unit_price),
        amount: parseOptionalNumber(row.amount),
      }));

    const payload: ManualCorrectionRequest = {
      expected_version: extraction.version,
      invoice_number: invoiceNumber.trim() || null,
      invoice_date: invoiceDate.trim() || null,
      supplier_name: supplierName.trim() || null,
      customer_name: customerName.trim() || null,
      currency: currency.trim().toUpperCase() || null,
      subtotal: parseOptionalNumber(subtotal),
      tax: parseOptionalNumber(tax),
      total: parseOptionalNumber(total),
      line_items: normalizedItems,
      resolution_note: resolutionNote.trim() || null,
      reconcile_after_save: reconcileAfterSave,
    };

    try {
      const saved = await onSave(payload);
      if (saved) {
        const firstErr = saved.validation_issues?.find((i) => !i.resolved);
        setSaveNotice({
          version: saved.version,
          isValid: saved.is_valid,
          issueMessage: firstErr?.message,
        });
      } else {
        setSaveNotice({
          version: extraction.version + 1,
          isValid: true,
        });
      }
      topBannerRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
    } catch (error) {
      setSaveNotice(null);
      if (error instanceof ApiError && (error.status === 409 || error.errorCode === "VERSION_CONFLICT")) {
        setConflictError(
          error.message ||
            "This extraction was updated by another reviewer while you were editing. Reload the latest version before saving."
        );
        return;
      }
      setSubmitError(
        error instanceof Error ? error.message : "Failed to save correction."
      );
    }
  }

  return (
    <form onSubmit={(e) => void handleSubmit(e)} noValidate className="space-y-5">
      <div ref={topBannerRef} />
      {saveNotice ? (
        <div
          role="status"
          className={[
            "flex items-start gap-2.5 rounded-[10px] border p-3.5 text-sm",
            saveNotice.isValid
              ? "border-[#A7F3D0] bg-[#ECFDF5] text-[#065F46]"
              : "border-[#FDE68A] bg-[#FFFBEB] text-[#92400E]",
          ].join(" ")}
        >
          {saveNotice.isValid ? (
            <CheckCircle2 className="mt-0.5 h-5 w-5 shrink-0 text-[#15803D]" aria-hidden="true" />
          ) : (
            <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0 text-[#D97706]" aria-hidden="true" />
          )}
          <div>
            <p className="font-semibold">
              {saveNotice.isValid
                ? `Saved Revision v${saveNotice.version} · All checks valid`
                : `Saved Revision v${saveNotice.version} — Still Marked Invalid / Needs Review`}
            </p>
            {saveNotice.issueMessage ? (
              <p className="mt-0.5 text-xs">{saveNotice.issueMessage}</p>
            ) : null}
          </div>
        </div>
      ) : null}

      {!canEdit ? (
        <div className="flex items-start gap-2.5 rounded-[10px] border border-[#E2E8F0] bg-[#F8FAFC] p-3.5 text-sm text-[#475569]">
          <Lock className="mt-0.5 h-4 w-4 shrink-0 text-[#64748B]" aria-hidden="true" />
          <span>
            Read-only inspection mode. Submitting extraction corrections and triggering post-save
            reconciliation requires at least the <strong className="text-[#0F172A]">reviewer</strong> role.
          </span>
        </div>
      ) : null}

      {conflictError ? (
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-3 rounded-[10px] border border-[#FDE68A] bg-[#FFFBEB] p-4 text-sm text-[#92400E]"
        >
          <div className="flex items-start gap-2.5">
            <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0 text-[#D97706]" aria-hidden="true" />
            <div>
              <p className="font-semibold">Version Conflict Detected (v{extraction.version})</p>
              <p className="text-xs mt-0.5">{conflictError}</p>
            </div>
          </div>
          {onReloadLatest ? (
            <Button
              type="button"
              variant="secondary"
              size="sm"
              onClick={() => void onReloadLatest()}
              leftIcon={<RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />}
            >
              Reload Latest
            </Button>
          ) : null}
        </div>
      ) : null}

      {submitError ? (
        <div
          role="alert"
          className="rounded-[10px] border border-[#FECACA] bg-[#FEF2F2] p-3.5 text-sm text-[#991B1B]"
        >
          {submitError}
        </div>
      ) : null}

      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
        <Input
          label="Invoice Number"
          value={invoiceNumber}
          disabled={!canEdit || saving}
          onChange={(e) => setInvoiceNumber(e.target.value)}
        />
        <Input
          label="Invoice Date"
          placeholder="YYYY-MM-DD"
          value={invoiceDate}
          disabled={!canEdit || saving}
          onChange={(e) => {
            setInvoiceDate(e.target.value);
            if (dateError) setDateError(undefined);
          }}
          onBlur={() => {
            if (invoiceDate.trim() && !isIsoDateValid(invoiceDate)) {
              setDateError("Use YYYY-MM-DD format.");
            }
          }}
          error={dateError}
        />
        <Input
          label="Currency"
          maxLength={10}
          value={currency}
          disabled={!canEdit || saving}
          onChange={(e) => setCurrency(e.target.value.toUpperCase())}
        />
        <Input
          label="Supplier Name"
          value={supplierName}
          disabled={!canEdit || saving}
          onChange={(e) => setSupplierName(e.target.value)}
        />
        <Input
          label="Customer Name"
          value={customerName}
          disabled={!canEdit || saving}
          onChange={(e) => setCustomerName(e.target.value)}
        />
      </div>

      <div className="rounded-[12px] border border-[#E2E8F0] bg-[#F8FAFC] p-4 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-semibold text-[#0F172A]">Financial Totals</h3>
          {canEdit ? (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={handleAutoComputeAmounts}
            >
              Recalculate from line items
            </Button>
          ) : null}
        </div>

        <div className="grid gap-4 sm:grid-cols-3">
          <Input
            label="Subtotal"
            type="number"
            step="0.01"
            value={subtotal}
            disabled={!canEdit || saving}
            className="tabular-nums text-right"
            onChange={(e) => setSubtotal(e.target.value)}
          />
          <Input
            label="Tax"
            type="number"
            step="0.01"
            value={tax}
            disabled={!canEdit || saving}
            className="tabular-nums text-right"
            onChange={(e) => setTax(e.target.value)}
          />
          <Input
            label="Total"
            type="number"
            step="0.01"
            value={total}
            disabled={!canEdit || saving}
            className="tabular-nums text-right font-semibold"
            onChange={(e) => setTotal(e.target.value)}
          />
        </div>

        {!numericCheck.totalMatchesSum || !numericCheck.subtotalMatchesLines ? (
          <div className="rounded-lg border border-[#FDE68A] bg-[#FFFBEB] px-3 py-2 text-xs text-[#92400E] space-y-1">
            {!numericCheck.subtotalMatchesLines ? (
              <>
                <p>
                  Line items sum to{" "}
                  <strong className="tabular-nums">
                    {formatCurrency(numericCheck.lineSum, currency)}
                  </strong>
                  , while subtotal is{" "}
                  <strong className="tabular-nums">
                    {formatCurrency(parseOptionalNumber(subtotal), currency)}
                  </strong>
                  .
                </p>
                <p className="opacity-90">
                  Tip: If the invoice includes a trade discount or shipping/handling charge, add it
                  as a line item (e.g. &quot;Trade Discount&quot; with negative Amount) or update Subtotal so validation passes.
                </p>
              </>
            ) : null}
            {!numericCheck.totalMatchesSum ? (
              <p>
                Subtotal + Tax equals{" "}
                <strong className="tabular-nums">
                  {formatCurrency(numericCheck.expectedTotal, currency)}
                </strong>
                , while Total is{" "}
                <strong className="tabular-nums">
                  {formatCurrency(numericCheck.actualTotal, currency)}
                </strong>
                .
              </p>
            ) : null}
          </div>
        ) : null}
      </div>

      {/* Line Items Table */}
      <div className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-semibold text-[#0F172A]">
            Line Items ({lineItems.length})
          </h3>
          {canEdit ? (
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={addLineItem}
              disabled={saving}
              leftIcon={<Plus className="h-3.5 w-3.5" aria-hidden="true" />}
            >
              Add Line Item
            </Button>
          ) : null}
        </div>

        {lineItems.length === 0 ? (
          <p className="rounded-[10px] border border-dashed border-[#CBD5E1] bg-[#F8FAFC] px-4 py-4 text-xs text-[#64748B]">
            No structured line items present for this extraction.
          </p>
        ) : (
          <div className="space-y-2.5">
            {lineItems.map((item, idx) => (
              <div
                key={`line-${idx}`}
                className="grid gap-3 rounded-[10px] border border-[#E2E8F0] bg-white p-3 sm:grid-cols-12 sm:items-end"
              >
                <div className="sm:col-span-5">
                  <Input
                    label={`Item #${idx + 1} Description`}
                    value={item.description}
                    disabled={!canEdit || saving}
                    onChange={(e) => updateLineItem(idx, { description: e.target.value })}
                  />
                </div>
                <div className="sm:col-span-2">
                  <Input
                    label="Qty"
                    type="number"
                    step="any"
                    value={item.quantity}
                    disabled={!canEdit || saving}
                    className="tabular-nums text-right"
                    onChange={(e) => updateLineItem(idx, { quantity: e.target.value })}
                  />
                </div>
                <div className="sm:col-span-2">
                  <Input
                    label="Unit Price"
                    type="number"
                    step="0.01"
                    value={item.unit_price}
                    disabled={!canEdit || saving}
                    className="tabular-nums text-right"
                    onChange={(e) => updateLineItem(idx, { unit_price: e.target.value })}
                  />
                </div>
                <div className="sm:col-span-2">
                  <Input
                    label="Amount"
                    type="number"
                    step="0.01"
                    value={item.amount}
                    disabled={!canEdit || saving}
                    className="tabular-nums text-right font-medium"
                    onChange={(e) => updateLineItem(idx, { amount: e.target.value })}
                  />
                </div>
                <div className="sm:col-span-1 flex justify-end">
                  {canEdit ? (
                    <button
                      type="button"
                      disabled={saving}
                      onClick={() => removeLineItem(idx)}
                      aria-label={`Remove line item ${idx + 1}`}
                      className="inline-flex h-11 w-10 items-center justify-center rounded-[10px] border border-[#E2E8F0] text-[#64748B] hover:bg-[#FEF2F2] hover:text-[#DC2626] cursor-pointer"
                    >
                      <Trash2 className="h-4 w-4" aria-hidden="true" />
                    </button>
                  ) : null}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      {canEdit ? (
        <div className="space-y-4 border-t border-[#E2E8F0] pt-4">
          <Textarea
            label="Audit Resolution Note"
            rows={2}
            placeholder="Describe what was verified or corrected against the source document..."
            value={resolutionNote}
            disabled={saving}
            onChange={(e) => setResolutionNote(e.target.value)}
          />

          <div className="flex flex-wrap items-center justify-between gap-4">
            <label className="inline-flex items-center gap-2.5 text-sm text-[#1E293B] cursor-pointer">
              <input
                type="checkbox"
                checked={reconcileAfterSave}
                disabled={saving}
                onChange={(e) => setReconcileAfterSave(e.target.checked)}
                className="h-4 w-4 rounded border-[#CBD5E1] text-[#0F4C5C] focus:ring-[#0F4C5C]"
              />
              <span>Run cross-document reconciliation immediately after saving</span>
            </label>

            <div className="flex items-center gap-3">
              <span className="text-xs font-mono text-[#64748B]">
                Expected Version: v{extraction.version}
              </span>
              <Button
                type="submit"
                variant="primary"
                size="md"
                loading={saving}
                leftIcon={<Save className="h-4 w-4" aria-hidden="true" />}
              >
                Save Correction
              </Button>
            </div>
          </div>
        </div>
      ) : null}
    </form>
  );
}
