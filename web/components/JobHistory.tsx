"use client";

import { useEffect, useState } from "react";

import { StatusChip } from "@/components/StatusChip";
import { mediaUrl } from "@/lib/api";
import { formatDate } from "@/lib/format";
import type { Job } from "@/lib/types";

interface JobHistoryProps {
  jobs: Job[];
  onRetry?: (job: Job) => void;
  retryingId?: string | null;
}

const ACTIVE_STATUSES = new Set(["QUEUED", "RUNNING"]);

export function JobHistory({ jobs, onRetry, retryingId }: JobHistoryProps) {
  const [expandedIds, setExpandedIds] = useState<Set<string>>(new Set());

  // The newest job and any in-flight jobs start expanded; older completed
  // renders stay collapsed until the user asks for them.
  useEffect(() => {
    setExpandedIds((prev) => {
      const next = new Set(prev);
      let changed = false;
      const ensure = (id: string) => {
        if (!next.has(id)) {
          next.add(id);
          changed = true;
        }
      };
      if (jobs[0]) ensure(jobs[0].id);
      for (const job of jobs) {
        if (ACTIVE_STATUSES.has(job.status)) ensure(job.id);
      }
      return changed ? next : prev;
    });
  }, [jobs]);

  function toggleExpanded(jobId: string) {
    setExpandedIds((prev) => {
      const next = new Set(prev);
      if (next.has(jobId)) {
        next.delete(jobId);
      } else {
        next.add(jobId);
      }
      return next;
    });
  }

  return (
    <div aria-live="polite">
      {jobs.map((job, index) => {
        const expanded = expandedIds.has(job.id);
        const renderNo = jobs.length - index;
        return (
          <div className="job-row" key={job.id}>
            <button
              type="button"
              className="job-toggle"
              aria-expanded={expanded}
              aria-label={`Render ${renderNo}, ${job.status}${expanded ? ", collapse" : ", expand"}`}
              onClick={() => toggleExpanded(job.id)}
            >
              <StatusChip status={job.status} />
              <span className="job-render-no">Render #{renderNo}</span>
              {index === 0 && <span className="chip chip-latest">Latest</span>}
              <span className="job-toggle-time">
                {formatDate(job.created_at)}
                {job.finished_at ? ` → ${formatDate(job.finished_at)}` : ""}
              </span>
              <span className="job-chevron" aria-hidden="true">
                {expanded ? "▾" : "▸"}
              </span>
            </button>

            {expanded && (
              <div className="job-details">
                {job.config && (
                  <div className="row-meta">
                    {job.config.scene_count} scenes · {job.config.total_duration_seconds}s · audio{" "}
                    {job.config.audio_source}
                    {job.config.subtitles ? " · subtitles" : ""}
                  </div>
                )}
                {job.error && <div className="job-error">{job.error}</div>}

                {job.status === "FAILED" && onRetry && (
                  <div className="job-actions">
                    <button
                      className="btn btn-sm"
                      onClick={() => onRetry(job)}
                      disabled={retryingId === job.id}
                    >
                      {retryingId === job.id ? "Retrying…" : "Retry render"}
                    </button>
                  </div>
                )}

                {(job.output_documentary || job.output_short) && (
                  <div className="job-outputs">
                    {job.output_documentary && (
                      <OutputPreview
                        key={job.output_documentary}
                        label="Documentary"
                        refValue={job.output_documentary}
                        vertical={false}
                      />
                    )}
                    {job.output_short && (
                      <OutputPreview
                        key={job.output_short}
                        label="Short vertical"
                        refValue={job.output_short}
                        vertical
                      />
                    )}
                  </div>
                )}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}

function OutputPreview({
  label,
  refValue,
  vertical,
}: {
  label: string;
  refValue: string;
  vertical: boolean;
}) {
  const [activated, setActivated] = useState(false);
  const [loadFailed, setLoadFailed] = useState(false);
  const [downloading, setDownloading] = useState(false);
  const [downloadFailed, setDownloadFailed] = useState(false);

  async function onDownload() {
    if (downloading) return;
    setDownloading(true);
    setDownloadFailed(false);
    let objectUrl: string | null = null;
    try {
      // A cross-origin <a download> is ignored by browsers (it navigates
      // instead), so fetch the export and download it via a blob URL.
      const response = await fetch(mediaUrl(refValue));
      if (!response.ok) {
        throw new Error(`Download failed (${response.status}).`);
      }
      const blob = await response.blob();
      objectUrl = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = objectUrl;
      anchor.download = refValue.split("/").pop() ?? "export.mp4";
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
    } catch {
      setDownloadFailed(true);
    } finally {
      setDownloading(false);
      if (objectUrl) {
        const url = objectUrl;
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      }
    }
  }

  return (
    <div className="job-output">
      <div className="job-output-head">
        <span className="job-output-label">{label}</span>
        <a href={mediaUrl(refValue)} target="_blank" rel="noreferrer">
          Open
        </a>
        <button type="button" onClick={() => void onDownload()} disabled={downloading}>
          {downloading ? "Downloading…" : "Download"}
        </button>
      </div>
      {!activated ? (
        <div className={vertical ? "job-frame job-frame-vertical" : "job-frame"}>
          <button
            type="button"
            className="job-play"
            onClick={() => setActivated(true)}
            aria-label={`Play ${label} preview`}
          >
            ▶ Play preview
          </button>
        </div>
      ) : (
        <video
          key={refValue}
          className={vertical ? "job-video job-video-vertical" : "job-video"}
          controls
          autoPlay
          preload="auto"
          src={mediaUrl(refValue)}
          onError={() => setLoadFailed(true)}
        />
      )}
      {loadFailed && (
        <div className="job-output-error" role="alert">
          {label} preview unavailable — the file may be missing. Try Download instead.
        </div>
      )}
      {downloadFailed && (
        <div className="job-output-error" role="alert">
          Download failed. Use Open to open the file instead.
        </div>
      )}
    </div>
  );
}
