"use client";

import type { ReactNode } from "react";

import { Button } from "@/components/ui/Button";
import { TableSkeleton } from "@/components/ui/Skeleton";

export interface TableColumn<T> {
  key: string;
  label: string;
  align?: "left" | "right" | "center";
  numeric?: boolean;
  stickyFirstColumn?: boolean;
  headerClassName?: string;
  cellClassName?: string;
  render: (row: T) => ReactNode;
}

export interface ResponsiveTableProps<T> {
  caption: string;
  showCaption?: boolean;
  columns: Array<TableColumn<T>>;
  data: T[];
  rowKey: (row: T) => string;
  loading?: boolean;
  emptyState?: ReactNode;
  onRowClick?: (row: T) => void;
  className?: string;
}

export function ResponsiveTable<T>({
  caption,
  showCaption = false,
  columns,
  data,
  rowKey,
  loading = false,
  emptyState,
  onRowClick,
  className = "",
}: ResponsiveTableProps<T>) {
  if (loading) {
    return <TableSkeleton rows={5} columns={Math.max(columns.length, 4)} />;
  }

  if (data.length === 0 && emptyState) {
    return <>{emptyState}</>;
  }

  return (
    <div
      tabIndex={0}
      role="region"
      aria-label={caption}
      className={[
        "responsive-data-table-wrap rounded-[12px] border border-[#E2E8F0] bg-white focus-visible:outline-2 focus-visible:outline-[#0F4C5C]",
        className,
      ]
        .filter(Boolean)
        .join(" ")}
    >
      <table className="responsive-data-table w-full border-collapse text-left text-sm">
        <caption className={showCaption ? "px-4 py-2 text-left text-xs text-[#475569]" : "visually-hidden"}>
          {caption}
        </caption>
        <thead className="sticky top-0 z-10 border-b border-[#E2E8F0] bg-[#F8FAFC] text-xs font-semibold uppercase tracking-wide text-[#475569]">
          <tr>
            {columns.map((col, idx) => (
              <th
                key={col.key}
                scope="col"
                className={[
                  "px-4 py-3 whitespace-nowrap",
                  col.align === "right" ? "text-right" : col.align === "center" ? "text-center" : "text-left",
                  idx === 0 && col.stickyFirstColumn !== false
                    ? "lg:sticky lg:left-0 lg:z-20 lg:bg-[#F8FAFC]"
                    : "",
                  col.headerClassName,
                ]
                  .filter(Boolean)
                  .join(" ")}
              >
                {col.label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="divide-y divide-[#F1F5F9]">
          {data.map((row) => (
            <tr
              key={rowKey(row)}
              onClick={onRowClick ? () => onRowClick(row) : undefined}
              className={[
                "transition-colors hover:bg-[#F8FAFC]",
                onRowClick ? "cursor-pointer" : "",
              ]
                .filter(Boolean)
                .join(" ")}
            >
              {columns.map((col, idx) => (
                <td
                  key={col.key}
                  data-label={col.label}
                  className={[
                    "px-4 py-3 align-middle text-[#1E293B]",
                    col.align === "right" ? "text-right" : col.align === "center" ? "text-center" : "text-left",
                    col.numeric ? "tabular-nums font-medium" : "",
                    idx === 0 && col.stickyFirstColumn !== false
                      ? "lg:sticky lg:left-0 lg:bg-white lg:group-hover:bg-[#F8FAFC]"
                      : "",
                    col.cellClassName,
                  ]
                    .filter(Boolean)
                    .join(" ")}
                >
                  {col.render(row)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function PaginationControls({
  total,
  limit,
  offset,
  onOffsetChange,
}: {
  total: number;
  limit: number;
  offset: number;
  onOffsetChange: (nextOffset: number) => void;
}) {
  if (total <= 0) return null;

  const start = offset + 1;
  const end = Math.min(offset + limit, total);
  const canPrev = offset > 0;
  const canNext = offset + limit < total;

  return (
    <div className="flex flex-wrap items-center justify-between gap-3 pt-4 text-sm text-[#475569]">
      <p className="tabular-nums">
        Showing <span className="font-semibold text-[#0F172A]">{start}</span>–
        <span className="font-semibold text-[#0F172A]">{end}</span> of{" "}
        <span className="font-semibold text-[#0F172A]">{total}</span>
      </p>
      <div className="flex items-center gap-2">
        <Button
          variant="outline"
          size="sm"
          disabled={!canPrev}
          onClick={() => onOffsetChange(Math.max(0, offset - limit))}
        >
          Previous
        </Button>
        <Button
          variant="outline"
          size="sm"
          disabled={!canNext}
          onClick={() => onOffsetChange(offset + limit)}
        >
          Next
        </Button>
      </div>
    </div>
  );
}
