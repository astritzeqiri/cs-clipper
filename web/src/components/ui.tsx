import type { ReactNode } from "react";
import { cx } from "../lib/format";

const TYPE_STYLES: Record<string, string> = {
  ace: "bg-[#ff4d6d]/15 text-[#ff8fa3] border-[#ff4d6d]/40",
  clutch: "bg-[#a970ff]/15 text-[#c9a7ff] border-[#a970ff]/40",
  "4k": "bg-accent/15 text-[#ffb37a] border-accent/40",
  "3k": "bg-[#ffd166]/12 text-[#ffd98a] border-[#ffd166]/35",
  "2k": "bg-[#4fb3f2]/12 text-[#9bd4f7] border-[#4fb3f2]/35",
  kill: "bg-white/5 text-muted border-line",
};

const TAG_LABEL: Record<string, string> = {
  opening: "Entry",
  awp: "AWP",
  noscope: "No-scope",
  wallbang: "Wallbang",
  smoke: "Through smoke",
  hs_streak: "HS streak",
};

export function TypeBadge({ type, label }: { type: string; label?: string }) {
  return (
    <span
      className={cx(
        "inline-flex min-w-11 justify-center rounded-md border px-2 py-0.5 text-xs font-semibold uppercase tracking-wide",
        TYPE_STYLES[type] ?? TYPE_STYLES.kill,
      )}
    >
      {label ?? type}
    </span>
  );
}

export function Tag({ tag }: { tag: string }) {
  const label = TAG_LABEL[tag];
  if (!label) return null;
  return <span className="rounded border border-line px-1.5 py-0.5 text-[11px] text-muted">{label}</span>;
}

export function PageHeader({ title, subtitle, actions }: { title: ReactNode; subtitle?: ReactNode; actions?: ReactNode }) {
  return (
    <div className="mb-6 flex flex-wrap items-end justify-between gap-4">
      <div className="min-w-0">
        <h1 className="text-2xl font-semibold tracking-tight">{title}</h1>
        {subtitle && <p className="mt-1 text-sm text-muted">{subtitle}</p>}
      </div>
      {actions && <div className="flex flex-wrap gap-2">{actions}</div>}
    </div>
  );
}

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="card flex flex-col items-center px-6 py-14 text-center">
      <p className="font-medium">{title}</p>
      {children && <div className="mt-2 max-w-md text-sm text-muted">{children}</div>}
    </div>
  );
}

export function Spinner() {
  return (
    <span
      aria-label="Loading"
      className="inline-block size-4 animate-spin rounded-full border-2 border-muted/40 border-t-accent"
    />
  );
}

export function Checkbox({
  checked,
  onChange,
  label,
  indeterminate,
}: {
  checked: boolean;
  onChange: (v: boolean) => void;
  label: string;
  indeterminate?: boolean;
}) {
  return (
    <input
      type="checkbox"
      aria-label={label}
      checked={checked}
      ref={(el) => {
        if (el) el.indeterminate = !!indeterminate;
      }}
      onChange={(e) => onChange(e.target.checked)}
      className="size-4 cursor-pointer accent-[var(--color-accent)]"
    />
  );
}
