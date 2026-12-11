"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { api, ApiError, isAbortError } from "@/lib/api";
import { formatClockSeconds, formatDate } from "@/lib/format";
import type { ClipQc, ClipReview } from "@/lib/types";

interface ClipQualityPanelProps {
  projectId: string;
  sourceId: string;
  clipId: string;
}

/**
 * Persisted QC result + editorial review for one completed clip.
 *
 * QC is advisory and independent of render status: its verdict and
 * findings are shown exactly as stored, and a QC failure never marks the
 * clip itself failed. Review (approve/reject) is a separate editorial
 * decision that the backend only accepts after QC execution completes;
 * its 409 explanations are surfaced verbatim.
 */
export function ClipQualityPanel({ projectId, sourceId, clipId }: ClipQualityPanelProps) {
  const [qc, setQc] = useState<ClipQc | null>(null);
  const [qcPending, setQcPending] = useState(true);
  const [qcError, setQcError] = useState<string | null>(null);
  const [review, setReview] = useState<ClipReview | null>(null);
  const [reviewLoaded, setReviewLoaded] = useState(false);
  const [reviewError, setReviewError] = useState<string | null>(null);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);

  const qcAbort = useRef<AbortController | null>(null);
  const reviewAbort = useRef<AbortController | null>(null);

  useEffect(
    () => () => {
      qcAbort.current?.abort();
      reviewAbort.current?.abort();
    },
    [],
  );

  const loadQc = useCallback(async () => {
    qcAbort.current?.abort();
    const controller = new AbortController();
    qcAbort.current = controller;
    try {
      const result = await api.getClipQc(projectId, sourceId, clipId, controller.signal);
      setQc(result);
      setQcPending(false);
      setQcError(null);
    } catch (err) {
      if (isAbortError(err)) return;
      if (err instanceof ApiError && err.status === 404) {
        // QC row not created yet (queued right after render completes).
        setQc(null);
        setQcPending(true);
        setQcError(null);
      } else {
        setQcError(err instanceof ApiError ? err.message : "Failed to load quality check.");
      }
    }
  }, [projectId, sourceId, clipId]);

  const loadReview = useCallback(async () => {
    reviewAbort.current?.abort();
    const controller = new AbortController();
    reviewAbort.current = controller;
    try {
      setReview(await api.getClipReview(projectId, sourceId, clipId, controller.signal));
      setReviewError(null);
    } catch (err) {
      if (isAbortError(err)) return;
      if (err instanceof ApiError && err.status === 404) {
        setReview(null); // No decision recorded yet — a normal state.
      } else {
        setReviewError(err instanceof ApiError ? err.message : "Failed to load review status.");
      }
    } finally {
      setReviewLoaded(true);
    }
  }, [projectId, sourceId, clipId]);

  useEffect(() => {
    void loadQc();
    void loadReview();
  }, [loadQc, loadReview]);

  // Poll only while QC is pending/active; stop at any terminal QC state.
  const qcActive =
    qcPending || qc?.state === "QUEUED" || qc?.state === "RUNNING";
  useEffect(() => {
    if (!qcActive) return;
    const timer = setInterval(() => {
      void loadQc();
    }, 2000);
    return () => clearInterval(timer);
  }, [qcActive, loadQc]);

  const reviewUnlocked = qc?.state === "COMPLETED";
  const decision = review?.decision ?? null;

  async function onApprove() {
    if (busy || decision === "APPROVED") return;
    setBusy(true);
    setActionError(null);
    try {
      setReview(await api.approveClip(projectId, sourceId, clipId));
    } catch (err) {
      setActionError(err instanceof ApiError ? err.message : "Failed to approve this clip.");
    } finally {
      setBusy(false);
    }
  }

  async function onReject() {
    if (busy || decision === "REJECTED") return;
    setBusy(true);
    setActionError(null);
    try {
      const updated = await api.rejectClip(projectId, sourceId, clipId, reason);
      setReview(updated);
      setReason("");
    } catch (err) {
      setActionError(err instanceof ApiError ? err.message : "Failed to reject this clip.");
    } finally {
      setBusy(false);
    }
  }

  const findings = Array.isArray(qc?.findings) ? qc.findings : [];
  const qcSummary = (() => {
    if (qcError && !qc) return { tone: "error" as const, text: qcError };
    if (qcPending || qc?.state === "QUEUED" || qc?.state === "RUNNING") {
      return { tone: "muted" as const, text: "Quality check pending…" };
    }
    if (!qc) return { tone: "muted" as const, text: "Quality check pending…" };
    if (qc.state === "FAILED") {
      return {
        tone: "error" as const,
        text: `Quality check could not finish${qc.error ? `: ${qc.error}` : "."} Your clip is unaffected — this check is advisory.`,
      };
    }
    if (qc.status === "pass") return { tone: "ok" as const, text: "Passed — no issues found." };
    if (qc.status === "warn") {
      return {
        tone: "warn" as const,
        text: "Completed with advisories. Advisory notes don't block download or approval.",
      };
    }
    if (qc.status === "incomplete") {
      return {
        tone: "warn" as const,
        text: "Quality check incomplete — some checks couldn't run. See the findings below.",
      };
    }
    return { tone: "muted" as const, text: "Quality check completed." };
  })();

  const decisionLabel =
    decision === "APPROVED"
      ? "Approved"
      : decision === "REJECTED"
        ? "Rejected"
        : "Not reviewed yet";

  return (
    <div className="clip-quality">
      <div className="clip-quality-section">
        <span className="meta-label">Quality check</span>
        <p className={`qc-summary qc-summary-${qcSummary.tone}`} role="status">
          {qcSummary.text}
        </p>
        {qcError && qc && (
          <p className="job-error" role="alert">
            {qcError}
          </p>
        )}
        {findings.length > 0 && (
          <ul className="qc-findings">
            {findings.map((finding, index) => (
              <li key={`${finding.code}-${index}`} className={`qc-finding qc-finding-${finding.severity}`}>
                <span className="qc-finding-severity">
                  {finding.severity === "error" ? "Problem" : "Advisory"}
                </span>
                <span>
                  {finding.message || finding.code}
                  {typeof finding.start === "number" && typeof finding.end === "number" && (
                    <span className="highlight-quote-time">
                      {" "}
                      {formatClockSeconds(finding.start)}–{formatClockSeconds(finding.end)}
                    </span>
                  )}
                </span>
              </li>
            ))}
          </ul>
        )}
      </div>

      <div className="clip-quality-section">
        <span className="meta-label">Review</span>
        <p className="qc-summary">
          <span
            className={`chip ${
              decision === "APPROVED"
                ? "chip-completed"
                : decision === "REJECTED"
                  ? "chip-failed"
                  : "chip-queued"
            }`}
          >
            {decisionLabel}
          </span>
          {review?.decided_at && <span className="row-meta"> · {formatDate(review.decided_at)}</span>}
        </p>
        {decision === "REJECTED" && review?.rejection_reason && (
          <p className="notice">Reason: “{review.rejection_reason}”</p>
        )}
        {reviewError && (
          <p className="job-error" role="alert">
            {reviewError}
          </p>
        )}
        {!reviewUnlocked && (
          <p className="field-hint">
            {qc?.state === "FAILED"
              ? "Review is unavailable because the quality check didn't complete."
              : "Approval and rejection unlock when the quality check completes."}
          </p>
        )}
        {actionError && (
          <div className="job-error" role="alert">
            {actionError}
          </div>
        )}
        <div className="review-actions">
          <button
            className="btn btn-sm btn-primary"
            onClick={() => void onApprove()}
            disabled={busy || !reviewUnlocked || decision === "APPROVED" || !reviewLoaded}
          >
            {busy && decision !== "REJECTED" ? "Saving…" : "Approve clip"}
          </button>
          <div className="inline-edit">
            <label className="visually-hidden" htmlFor={`reject-reason-${clipId}`}>
              Rejection reason (optional)
            </label>
            <input
              id={`reject-reason-${clipId}`}
              className="input"
              placeholder="Reason (optional)"
              maxLength={500}
              value={reason}
              disabled={busy || !reviewUnlocked}
              onChange={(e) => setReason(e.target.value)}
            />
            <button
              className="btn btn-sm btn-ghost btn-danger"
              onClick={() => void onReject()}
              disabled={busy || !reviewUnlocked || decision === "REJECTED" || !reviewLoaded}
            >
              Reject clip
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
