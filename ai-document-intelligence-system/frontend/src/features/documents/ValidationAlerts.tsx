import { AlertCircle, CheckCircle2, TriangleAlert } from "lucide-react";

import type { ValidationIssueResponse } from "@/types/api";

export function ValidationAlerts({
  isValid,
  needsManualReview,
  issues,
  uncertainFields = [],
}: {
  isValid: boolean;
  needsManualReview: boolean;
  issues: ValidationIssueResponse[];
  uncertainFields?: string[];
}) {
  if (isValid && !needsManualReview && issues.length === 0 && uncertainFields.length === 0) {
    return (
      <div className="flex items-start gap-2.5 rounded-[10px] border border-[#A7F3D0] bg-[#ECFDF5] p-3.5 text-sm text-[#065F46]">
        <CheckCircle2 className="mt-0.5 h-5 w-5 shrink-0 text-[#15803D]" aria-hidden="true" />
        <div>
          <p className="font-semibold">All validation checks passed</p>
          <p className="text-xs opacity-90">
            Subtotal, tax, total, and required invoice metadata are internally consistent.
          </p>
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-2.5">
      {needsManualReview ? (
        <div className="flex items-start gap-2.5 rounded-[10px] border border-[#FDE68A] bg-[#FFFBEB] p-3.5 text-sm text-[#92400E]">
          <TriangleAlert className="mt-0.5 h-5 w-5 shrink-0 text-[#D97706]" aria-hidden="true" />
          <div>
            <p className="font-semibold">Manual Review Recommended</p>
            <p className="text-xs opacity-90">
              Verify highlighted values against the source document and save with an audit note.
            </p>
          </div>
        </div>
      ) : null}

      {uncertainFields.length > 0 ? (
        <div className="rounded-[10px] border border-[#FDE68A] bg-[#FFFBEB] p-3 text-xs text-[#92400E]">
          <p className="font-semibold">Low-Confidence Fields Detected:</p>
          <p className="mt-0.5 font-mono">{uncertainFields.join(", ")}</p>
        </div>
      ) : null}

      {issues.length > 0 ? (
        <ul className="space-y-2">
          {issues.map((issue) => {
            const isWarn = issue.severity === "warning" || issue.resolved;
            return (
              <li
                key={issue.id}
                className={[
                  "flex items-start gap-2.5 rounded-[10px] border p-3 text-sm",
                  issue.resolved
                    ? "border-[#E2E8F0] bg-[#F8FAFC] text-[#475569]"
                    : isWarn
                      ? "border-[#FDE68A] bg-[#FFFBEB] text-[#92400E]"
                      : "border-[#FECACA] bg-[#FEF2F2] text-[#991B1B]",
                ].join(" ")}
              >
                {issue.resolved ? (
                  <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-[#15803D]" aria-hidden="true" />
                ) : isWarn ? (
                  <TriangleAlert className="mt-0.5 h-4 w-4 shrink-0 text-[#D97706]" aria-hidden="true" />
                ) : (
                  <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-[#DC2626]" aria-hidden="true" />
                )}
                <div className="min-w-0 text-xs leading-relaxed">
                  <p className="font-semibold uppercase tracking-wide mb-0.5">
                    {[issue.field_name, issue.rule_code, issue.resolved ? "RESOLVED" : null]
                      .filter(Boolean)
                      .join(" · ")}
                  </p>
                  <p>{issue.message}</p>
                </div>
              </li>
            );
          })}
        </ul>
      ) : null}
    </div>
  );
}
