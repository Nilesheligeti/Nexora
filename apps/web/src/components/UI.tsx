import type { ReactNode } from "react";

export function PageHeader({
  title,
  subtitle,
  actions,
}: {
  title: string;
  subtitle: string;
  actions?: ReactNode;
}) {
  return (
    <header className="page-header">
      <div>
        <h1>{title}</h1>
        <p>{subtitle}</p>
      </div>
      {actions && <div className="row">{actions}</div>}
    </header>
  );
}

export function MetricCard({
  label,
  value,
  sub,
}: {
  label: string;
  value: string | number;
  sub?: string;
}) {
  return (
    <div className="metric-card">
      <div className="metric-label">{label}</div>
      <div className="metric-value">{value}</div>
      {sub && <div className="metric-sub">{sub}</div>}
    </div>
  );
}

export function StatusBadge({ status }: { status: string }) {
  const s = status.toUpperCase();
  const cls =
    s === "OK" || s === "READY" || s === "COMPLETED" || s === "APPROVED" || s === "ACTIVE" || s === "HEALTHY"
      ? "ok"
      : s === "WAITING_HITL" || s === "PENDING" || s === "DEGRADED" || s === "VERIFYING" || s === "DRAFT"
        ? "warn"
        : s === "FAILED" || s === "ERROR" || s === "UNREACHABLE" || s === "REJECTED" || s === "CANCELLED"
          ? "err"
          : "info";
  return <span className={`badge ${cls}`}>{status}</span>;
}

export function EmptyState({ text }: { text: string }) {
  return <div className="empty-state">{text}</div>;
}

export function ErrorBanner({ message }: { message: string }) {
  return <div className="banner-err">{message}</div>;
}
