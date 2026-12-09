const LABELS: Record<string, string> = {
  ACTIVE: "Active",
  ARCHIVED: "Archived",
  QUEUED: "Queued",
  RUNNING: "Running",
  COMPLETED: "Completed",
  FAILED: "Failed",
  CANCELLED: "Cancelled",
};

export function StatusChip({ status }: { status: string }) {
  const key = status.toLowerCase();
  return <span className={`chip chip-${key}`}>{LABELS[status] ?? status}</span>;
}
