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

export function JobHistory({ jobs, onRetry, retryingId }: JobHistoryProps) {
  const [mediaAvailable, setMediaAvailable] = useState<Record<string, boolean>>({});

  // Confirm completed exports exist before offering playback or downloads.
  useEffect(() => {
    const refs = jobs
      .flatMap((job) => [job.output_documentary, job.output_short])
      .filter((ref): ref is string => ref != null && !(ref in mediaAvailable));
    let cancelled = false;
    for (const ref of refs) {
      fetch(mediaUrl(ref), { method: "HEAD" })
        .then((response) => {
          if (!cancelled) setMediaAvailable((prev) => ({ ...prev, [ref]: response.ok }));
        })
        .catch(() => {
          if (!cancelled) setMediaAvailable((prev) => ({ ...prev, [ref]: false }));
        });
    }
    return () => {
      cancelled = true;
    };
  }, [jobs, mediaAvailable]);

  return (
    <div aria-live="polite">
      {jobs.map((job) => (
        <div className="job-row" key={job.id}>
          <div className="job-head">
            <StatusChip status={job.status} />
            <span className="job-id">{job.id.slice(0, 10)}</span>
          </div>
          <div className="row-meta">
            {formatDate(job.created_at)}
            {job.finished_at ? ` → ${formatDate(job.finished_at)}` : ""}
          </div>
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
                  label="Documentary"
                  refValue={job.output_documentary}
                  available={mediaAvailable[job.output_documentary]}
                  vertical={false}
                />
              )}
              {job.output_short && (
                <OutputPreview
                  label="Short vertical"
                  refValue={job.output_short}
                  available={mediaAvailable[job.output_short]}
                  vertical
                />
              )}
            </div>
          )}
        </div>
      ))}
    </div>
  );
}

function OutputPreview({
  label,
  refValue,
  available,
  vertical,
}: {
  label: string;
  refValue: string;
  available: boolean | undefined;
  vertical: boolean;
}) {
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

  if (available === false) {
    return <span className="job-output-missing">{label} export unavailable on disk</span>;
  }
  if (available === undefined) {
    return <span className="job-output-missing">{label}: checking export…</span>;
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
      <video
        key={refValue}
        className={vertical ? "job-video job-video-vertical" : "job-video"}
        controls
        preload="metadata"
        src={mediaUrl(refValue)}
      />
      {downloadFailed && (
        <div className="job-output-error" role="alert">
          Download failed. Use Open to open the file instead.
        </div>
      )}
    </div>
  );
}
