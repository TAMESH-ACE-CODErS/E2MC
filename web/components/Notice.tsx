"use client";

interface NoticeProps {
  message: string;
  tone?: "success" | "info";
  onDismiss?: () => void;
}

export function Notice({ message, tone = "success", onDismiss }: NoticeProps) {
  return (
    <div className={`notice-banner notice-${tone}`} role="status">
      <span>{message}</span>
      {onDismiss && (
        <button className="btn btn-sm btn-ghost" onClick={onDismiss} aria-label="Dismiss message">
          Dismiss
        </button>
      )}
    </div>
  );
}
