import type { SVGProps } from "react";

type IconProps = SVGProps<SVGSVGElement>;

const baseProps: IconProps = {
  width: 20,
  height: 20,
  viewBox: "0 0 24 24",
  fill: "none",
  stroke: "currentColor",
  strokeWidth: 1.5,
  strokeLinecap: "round",
  strokeLinejoin: "round",
  "aria-hidden": true,
};

/** Droplet icon (Doc / Water metric in design sheet) */
export function IconDroplet(props: IconProps) {
  return (
    <svg {...baseProps} {...props}>
      <path d="M12 2.7c0 0-6.5 7.1-6.5 11.6a6.5 6.5 0 0 0 13 0C18.5 9.8 12 2.7 12 2.7Z" />
      <path d="M9.5 15a2.5 2.5 0 0 0 2.5 2.5" />
    </svg>
  );
}

/** Sun icon (SQL / Light metric in design sheet) */
export function IconSun(props: IconProps) {
  return (
    <svg {...baseProps} {...props}>
      <circle cx="12" cy="12" r="4" />
      <path d="M12 2.5v2M12 19.5v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2.5 12h2M19.5 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" />
    </svg>
  );
}

/** Seed / Egg-shield icon (Humidity / Log metric in design sheet) */
export function IconSeed(props: IconProps) {
  return (
    <svg {...baseProps} {...props}>
      <path d="M12 3C8.5 7.2 6.5 10.6 6.5 14a5.5 5.5 0 0 0 11 0C17.5 10.6 15.5 7.2 12 3Z" />
      <path d="M9 12.5c1.8-.9 4.2-.9 6 0" />
    </svg>
  );
}

/** Gauge / Thermometer icon (Temperature / Health metric in design sheet) */
export function IconGauge(props: IconProps) {
  return (
    <svg {...baseProps} {...props}>
      <path d="M14 14.76V5a2 2 0 1 0-4 0v9.76a4 4 0 1 0 4 0Z" />
      <path d="M5 7h2M5 10h2" />
    </svg>
  );
}

/** Sprout icon (Investigate / Plants in bottom nav) */
export function IconSprout(props: IconProps) {
  return (
    <svg {...baseProps} {...props}>
      <path d="M12 20v-8" />
      <path d="M12 13c0-4 3-6.5 6.5-6.5 0 3.5-2.5 6.5-6.5 6.5Z" />
      <path d="M12 11c0-3.5-2.5-5.5-5.5-5.5 0 3 2 5.5 5.5 5.5Z" />
      <path d="M8 20h8" />
    </svg>
  );
}

/** Home icon (Ask / Home in bottom nav) */
export function IconHome(props: IconProps) {
  return (
    <svg {...baseProps} {...props}>
      <path d="M3.5 10.5 12 3.5l8.5 7v9a1 1 0 0 1-1 1h-5v-5.5a2.5 2.5 0 0 0-5 0V20.5h-5a1 1 0 0 1-1-1v-9Z" />
    </svg>
  );
}

/** Open Book icon (Report / Journal in bottom nav) */
export function IconBook(props: IconProps) {
  return (
    <svg {...baseProps} {...props}>
      <path d="M12 6.5c-2-1.5-5.5-2-8-1.5v13c2.5-.5 6 0 8 1.5 2-1.5 5.5-2 8-1.5V5c-2.5-.5-6 0-8 1.5Z" />
      <path d="M12 6.5v13" />
    </svg>
  );
}

/** Sync / Refresh circle icon (Card badge & icon set) */
export function IconSync(props: IconProps) {
  return (
    <svg {...baseProps} {...props}>
      <path d="M4 12a8 8 0 0 1 13.7-5.6L20 8.5" />
      <path d="M20 4.5v4h-4" />
      <path d="M20 12a8 8 0 0 1-13.7 5.6L4 15.5" />
      <path d="M4 19.5v-4h4" />
    </svg>
  );
}

/** Cloud-Sun warning icon ("Needs more light" / Gaps tag) */
export function IconCloudAlert(props: IconProps) {
  return (
    <svg {...baseProps} {...props}>
      <path d="M7 18h10a4 4 0 0 0 .5-7.97A5.5 5.5 0 0 0 7 9.5a3.5 3.5 0 0 0 0 8.5Z" />
      <path d="M14 5.5V4M17.5 7l1-1" />
    </svg>
  );
}

/** Profile / User circle icon (Sources / Profile in bottom nav) */
export function IconUser(props: IconProps) {
  return (
    <svg {...baseProps} {...props}>
      <circle cx="12" cy="12" r="9" />
      <circle cx="12" cy="9.5" r="2.8" />
      <path d="M7 18.2a5.5 5.5 0 0 1 10 0" />
    </svg>
  );
}

/** Calendar icon (Timeline in report & icon set) */
export function IconCalendar(props: IconProps) {
  return (
    <svg {...baseProps} {...props}>
      <rect x="4" y="5.5" width="16" height="14.5" rx="2.5" />
      <path d="M8 3.5v3M16 3.5v3M4 10h16" />
    </svg>
  );
}

/** Gear / Settings icon */
export function IconGear(props: IconProps) {
  return (
    <svg {...baseProps} {...props}>
      <circle cx="12" cy="12" r="3" />
      <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09a1.65 1.65 0 0 0 1.51-1 1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9c.26.6.78 1 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1Z" />
    </svg>
  );
}
