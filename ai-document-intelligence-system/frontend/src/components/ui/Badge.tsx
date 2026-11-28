import {
  AlertCircle,
  Ban,
  CheckCircle2,
  Clock,
  Loader2,
  ShieldCheck,
  TriangleAlert,
} from "lucide-react";
import type { ReactNode } from "react";

export type BadgeTone = "neutral" | "success" | "warning" | "danger" | "info" | "teal";

const TONE_CLASSES: Record<BadgeTone, string> = {
  neutral: "bg-[#F1F5F9] text-[#334155] border-[#CBD5E1]",
  success: "bg-[#ECFDF5] text-[#15803D] border-[#A7F3D0]",
  warning: "bg-[#FFFBEB] text-[#B45309] border-[#FDE68A]",
  danger: "bg-[#FEF2F2] text-[#DC2626] border-[#FECACA]",
  info: "bg-[#EFF6FF] text-[#0369A1] border-[#BFDBFE]",
  teal: "bg-[#E6F4F1] text-[#0F4C5C] border-[#B2DDD5]",
};

export interface BadgeProps {
  tone?: BadgeTone;
  icon?: ReactNode;
  children: ReactNode;
  className?: string;
}

export function Badge({ tone = "neutral", icon, children, className = "" }: BadgeProps) {
  return (
    <span
      className={[
        "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-medium whitespace-nowrap",
        TONE_CLASSES[tone],
        className,
      ]
        .filter(Boolean)
        .join(" ")}
    >
      {icon}
      <span>{children}</span>
    </span>
  );
}

const STATUS_STYLE_MAP: Record<
  string,
  { tone: BadgeTone; label: string; iconKind: "check" | "clock" | "spin" | "warn" | "error" | "ban" | "shield" }
> = {
  completed: { tone: "success", label: "Completed", iconKind: "check" },
  matched: { tone: "success", label: "Matched", iconKind: "check" },
  healthy: { tone: "success", label: "Healthy", iconKind: "check" },
  active: { tone: "success", label: "Active", iconKind: "check" },
  valid: { tone: "success", label: "Valid", iconKind: "check" },
  pending: { tone: "neutral", label: "Pending", iconKind: "clock" },
  queued: { tone: "info", label: "Queued", iconKind: "clock" },
  processing: { tone: "info", label: "Processing", iconKind: "spin" },
  running: { tone: "info", label: "Running", iconKind: "spin" },
  needs_review: { tone: "warning", label: "Needs Review", iconKind: "warn" },
  partial: { tone: "warning", label: "Partial", iconKind: "warn" },
  partial_match: { tone: "warning", label: "Partial Match", iconKind: "warn" },
  degraded: { tone: "warning", label: "Degraded", iconKind: "warn" },
  failed: { tone: "danger", label: "Failed", iconKind: "error" },
  mismatch: { tone: "danger", label: "Mismatch", iconKind: "error" },
  missing_document: { tone: "danger", label: "Missing Document", iconKind: "error" },
  invalid: { tone: "danger", label: "Invalid", iconKind: "error" },
  cancelled: { tone: "neutral", label: "Cancelled", iconKind: "ban" },
  inactive: { tone: "neutral", label: "Inactive", iconKind: "ban" },
  viewer: { tone: "neutral", label: "Viewer", iconKind: "shield" },
  operator: { tone: "info", label: "Operator", iconKind: "shield" },
  reviewer: { tone: "teal", label: "Reviewer", iconKind: "shield" },
  admin: { tone: "success", label: "Admin", iconKind: "shield" },
};

function renderStatusIcon(kind: (typeof STATUS_STYLE_MAP)[string]["iconKind"]) {
  switch (kind) {
    case "check":
      return <CheckCircle2 className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />;
    case "clock":
      return <Clock className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />;
    case "spin":
      return <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin" aria-hidden="true" />;
    case "warn":
      return <TriangleAlert className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />;
    case "error":
      return <AlertCircle className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />;
    case "ban":
      return <Ban className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />;
    case "shield":
      return <ShieldCheck className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />;
  }
}

export function StatusBadge({
  status,
  className = "",
}: {
  status: string;
  className?: string;
}) {
  const key = status.toLowerCase();
  const mapped = STATUS_STYLE_MAP[key];
  if (!mapped) {
    return (
      <Badge tone="neutral" className={className}>
        {status.replace(/_/g, " ")}
      </Badge>
    );
  }
  return (
    <Badge tone={mapped.tone} icon={renderStatusIcon(mapped.iconKind)} className={className}>
      {mapped.label}
    </Badge>
  );
}
