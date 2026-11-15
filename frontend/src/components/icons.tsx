import type { SVGProps } from "react";

type IconProps = SVGProps<SVGSVGElement> & { size?: number };

function Base({ size = 18, children, ...props }: IconProps) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.6}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
      {...props}
    >
      {children}
    </svg>
  );
}

export const IconFlow = (props: IconProps) => (
  <Base {...props}>
    <path d="M3 7h6l2 3h10" />
    <path d="M3 17h4l3-4h11" />
    <circle cx="3" cy="7" r="1.2" fill="currentColor" stroke="none" />
    <circle cx="3" cy="17" r="1.2" fill="currentColor" stroke="none" />
  </Base>
);

export const IconHammer = (props: IconProps) => (
  <Base {...props}>
    <path d="M14 5l5 5-2.5 2.5-5-5z" />
    <path d="M12.5 6.5L4 15v5h5l8.5-8.5" />
    <path d="M15.5 3.5l5 5" />
  </Base>
);

export const IconLedger = (props: IconProps) => (
  <Base {...props}>
    <rect x="4" y="3" width="16" height="18" rx="1.5" />
    <path d="M8 3v18M11 8h6M11 12h6M11 16h4" />
  </Base>
);

export const IconScale = (props: IconProps) => (
  <Base {...props}>
    <path d="M12 4v16M7 20h10M5 8h14" />
    <path d="M5 8l-2.5 5a3 3 0 006 0zM19 8l-2.5 5a3 3 0 006 0z" />
  </Base>
);

export const IconClock = (props: IconProps) => (
  <Base {...props}>
    <circle cx="12" cy="12" r="8.5" />
    <path d="M12 7.5V12l3 2" />
  </Base>
);

export const IconTimeline = (props: IconProps) => (
  <Base {...props}>
    <path d="M6 4v16" />
    <circle cx="6" cy="8" r="2" />
    <circle cx="6" cy="16" r="2" />
    <path d="M10 8h9M10 16h6" />
  </Base>
);

export const IconBank = (props: IconProps) => (
  <Base {...props}>
    <path d="M3 9l9-5 9 5M4 9h16M5 9v8M9 9v8M15 9v8M19 9v8M3 20h18" />
  </Base>
);

export const IconArrowRight = (props: IconProps) => (
  <Base {...props}>
    <path d="M4 12h16M14 6l6 6-6 6" />
  </Base>
);

export const IconCheck = (props: IconProps) => (
  <Base {...props}>
    <path d="M4 12.5l5 5L20 6.5" />
  </Base>
);

export const IconAlert = (props: IconProps) => (
  <Base {...props}>
    <path d="M12 3l9 17H3z" />
    <path d="M12 9v5M12 17h.01" />
  </Base>
);

export const IconInfo = (props: IconProps) => (
  <Base {...props}>
    <circle cx="12" cy="12" r="9" />
    <path d="M12 11v5M12 8h.01" />
  </Base>
);

export const IconSun = (props: IconProps) => (
  <Base {...props}>
    <circle cx="12" cy="12" r="4" />
    <path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" />
  </Base>
);

export const IconMoon = (props: IconProps) => (
  <Base {...props}>
    <path d="M20 14.5A8.5 8.5 0 019.5 4 8.5 8.5 0 1020 14.5z" />
  </Base>
);

export const IconClose = (props: IconProps) => (
  <Base {...props}>
    <path d="M6 6l12 12M18 6L6 18" />
  </Base>
);

export const IconCopy = (props: IconProps) => (
  <Base {...props}>
    <rect x="9" y="9" width="11" height="11" rx="1.5" />
    <path d="M15 5H5.5A1.5 1.5 0 004 6.5V16" />
  </Base>
);

export const IconRefresh = (props: IconProps) => (
  <Base {...props}>
    <path d="M20 7v5h-5" />
    <path d="M19 12a7 7 0 10-2 5" />
  </Base>
);

export const IconChevronRight = (props: IconProps) => (
  <Base {...props}>
    <path d="M9 5l7 7-7 7" />
  </Base>
);

export const IconPlus = (props: IconProps) => (
  <Base {...props}>
    <path d="M12 5v14M5 12h14" />
  </Base>
);

export const IconMinus = (props: IconProps) => (
  <Base {...props}>
    <path d="M5 12h14" />
  </Base>
);

export const IconFile = (props: IconProps) => (
  <Base {...props}>
    <path d="M6 3h8l4 4v14H6z" />
    <path d="M14 3v5h5M9 13h6M9 17h6" />
  </Base>
);

export const IconSplit = (props: IconProps) => (
  <Base {...props}>
    <path d="M4 12h5M9 12l5-5h6M9 12l5 5h6" />
    <circle cx="4" cy="12" r="1.2" fill="currentColor" stroke="none" />
  </Base>
);

export const IconArrowDown = (props: IconProps) => (
  <Base {...props}>
    <path d="M12 4v16M6 14l6 6 6-6" />
  </Base>
);
