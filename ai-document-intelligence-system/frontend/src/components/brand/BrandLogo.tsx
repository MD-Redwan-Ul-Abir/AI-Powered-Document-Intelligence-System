import { useId } from "react";

export type BrandLogoSize = "sm" | "md" | "lg";

const MARK_SIZE_CLASSES: Record<BrandLogoSize, string> = {
  sm: "h-8 w-8",
  md: "h-9 w-9",
  lg: "h-12 w-12",
};

export function BrandMark({
  size = "md",
  className = "",
}: {
  size?: BrandLogoSize;
  className?: string;
}) {
  const uid = useId().replace(/:/g, "");
  const bgId = `docintel-bg-${uid}`;
  const badgeId = `docintel-badge-${uid}`;

  return (
    <svg
      xmlns="http://www.w3.org/2000/svg"
      viewBox="0 0 64 64"
      fill="none"
      aria-hidden="true"
      className={`shrink-0 ${MARK_SIZE_CLASSES[size]} ${className}`.trim()}
    >
      <defs>
        <linearGradient id={bgId} x1="8" y1="6" x2="58" y2="60" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#0F4C5C" />
          <stop offset="100%" stopColor="#176B7E" />
        </linearGradient>
        <linearGradient id={badgeId} x1="36" y1="36" x2="56" y2="56" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#14B8A6" />
          <stop offset="100%" stopColor="#0F9F76" />
        </linearGradient>
      </defs>

      <rect x="2" y="2" width="60" height="60" rx="16" fill={`url(#${bgId})`} />
      <rect
        x="2.75"
        y="2.75"
        width="58.5"
        height="58.5"
        rx="15.25"
        stroke="#FFFFFF"
        strokeOpacity="0.16"
        strokeWidth="1.5"
      />

      <path
        d="M19 14C17.3431 14 16 15.3431 16 17V45C16 46.6569 17.3431 48 19 48H35.5C34.2 46.2 33.4 44 33.4 41.6C33.4 35.6 38.2 30.8 44.2 30.8C45.5 30.8 46.8 31.05 48 31.5V22.5L39.5 14H19Z"
        fill="#FFFFFF"
        fillOpacity="0.96"
      />
      <path d="M39.5 14V20.5C39.5 21.6046 40.3954 22.5 41.5 22.5H48L39.5 14Z" fill="#BAE6DF" />

      <rect x="21.5" y="23" width="12.5" height="2.6" rx="1.3" fill="#0F4C5C" fillOpacity="0.88" />
      <rect x="21.5" y="29" width="17" height="2.4" rx="1.2" fill="#0F4C5C" fillOpacity="0.45" />
      <rect x="21.5" y="34.5" width="10.5" height="2.4" rx="1.2" fill="#0F4C5C" fillOpacity="0.45" />
      <rect x="21.5" y="40" width="8.5" height="2.4" rx="1.2" fill="#14B8A6" />

      <circle
        cx="44.5"
        cy="42.5"
        r="11.5"
        fill={`url(#${badgeId})`}
        stroke="#0F4C5C"
        strokeWidth="2.5"
      />
      <path
        d="M39.8 42.6L43.0 45.8L49.5 39.2"
        stroke="#FFFFFF"
        strokeWidth="2.8"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

export function BrandLogo({
  size = "md",
  showSubtitle = true,
  centered = false,
  className = "",
}: {
  size?: BrandLogoSize;
  showSubtitle?: boolean;
  centered?: boolean;
  className?: string;
}) {
  const titleSizeClass =
    size === "lg" ? "text-lg" : size === "sm" ? "text-xs" : "text-sm";
  const subtitleSizeClass = size === "lg" ? "text-xs" : "text-[11px]";

  return (
    <span
      className={[
        "inline-flex items-center gap-3 min-w-0",
        centered ? "justify-center text-left" : "",
        className,
      ]
        .filter(Boolean)
        .join(" ")}
    >
      <BrandMark size={size} />
      <span className="min-w-0 leading-tight">
        <span
          className={`block font-bold tracking-tight text-[#0F172A] truncate ${titleSizeClass}`}
        >
          DocIntel Financial
        </span>
        {showSubtitle ? (
          <span className={`block text-[#64748B] truncate ${subtitleSizeClass}`}>
            Document &amp; Audit Intelligence
          </span>
        ) : null}
      </span>
    </span>
  );
}

