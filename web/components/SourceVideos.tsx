"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { ClipQualityPanel } from "@/components/ClipQualityPanel";
import { StatusChip } from "@/components/StatusChip";
import { API_BASE, api, ApiError, isAbortError } from "@/lib/api";
import { formatBytes, formatDate } from "@/lib/format";
import type { ClipJob, HighlightDetail, SourceSummary } from "@/lib/types";

const PHASE_LABELS: Record<string, string> = {
  queued: "Waiting to start",
  probing: "Inspecting your video…",
  extracting_audio: "Preparing audio for transcription…",
  transcribing: "Transcribing speech…",
  detecting_scenes: "Finding scenes…",
  finalizing: "Finishing analysis…",
  completed: "Analysis complete",
  failed: "Analysis failed",
  cancelled: "Analysis cancelled",
};

const ACTIVE_STATUSES = new Set(["QUEUED", "RUNNING"]);

function formatClock(seconds: number): string {
  const total = Math.max(0, Math.round(seconds));
  const m = Math.floor(total / 60);
  const s = total % 60;
  return `${m}:${String(s).padStart(2, "0")}`;
}

const HIGHLIGHT_PHASES: Record<string, string> = {
  queued: "Waiting to start",
  generating: "Finding promising moments…",
  refining: "Reviewing moments…",
  finalizing: "Finishing up…",
  completed: "Moments ready",
  failed: "Highlight search failed",
  cancelled: "Highlight search cancelled",
  not_started: "Not started",
};

const CLIP_PHASES: Record<string, string> = {
  queued: "Waiting to start",
  rendering: "Rendering your clip…",
  verifying: "Checking the finished clip…",
  finalizing: "Finishing up…",
  completed: "Clip ready",
  failed: "Clip generation failed",
  cancelled: "Clip generation cancelled",
};

/** Honest profile naming: only the original profile renders today. */
function profileLabel(profile: string): string {
  return profile === "original" ? "Original profile" : `${profile} profile`;
}

function HighlightPanel({ projectId, sourceId }: { projectId: string; sourceId: string }) {
  const [detail, setDetail] = useState<HighlightDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [jobs, setJobs] = useState<ClipJob[] | null>(null);
  const [jobsError, setJobsError] = useState<string | null>(null);
  const [busyClip, setBusyClip] = useState(false);
  const [previewId, setPreviewId] = useState<string | null>(null);
  const [qualityIds, setQualityIds] = useState<Set<string>>(new Set());
  // In-flight poll requests: starting a new load aborts the previous one,
  // and unmount aborts whatever is still pending, so navigation never
  // surfaces a spurious "failed to load" error.
  const highlightsAbort = useRef<AbortController | null>(null);
  const jobsAbort = useRef<AbortController | null>(null);

  useEffect(
    () => () => {
      highlightsAbort.current?.abort();
      jobsAbort.current?.abort();
    },
    [],
  );

  const load = useCallback(async () => {
    highlightsAbort.current?.abort();
    const controller = new AbortController();
    highlightsAbort.current = controller;
    try {
      setDetail(await api.getHighlights(projectId, sourceId, controller.signal));
      setError(null);
    } catch (err) {
      if (isAbortError(err)) return;
      setError(err instanceof ApiError ? err.message : "Failed to load highlights.");
    }
  }, [projectId, sourceId]);

  useEffect(() => {
    void load();
  }, [load]);

  const active = detail !== null && ACTIVE_STATUSES.has(detail.status);
  useEffect(() => {
    if (!active) return;
    const timer = setInterval(() => {
      void load();
    }, 2000);
    return () => clearInterval(timer);
  }, [active, load]);

  const loadJobs = useCallback(async () => {
    jobsAbort.current?.abort();
    const controller = new AbortController();
    jobsAbort.current = controller;
    try {
      const list = await api.listClips(projectId, sourceId, controller.signal);
      setJobs(Array.isArray(list) ? list : []);
      setJobsError(null);
    } catch (err) {
      if (isAbortError(err)) return;
      setJobsError(err instanceof ApiError ? err.message : "Failed to load clips.");
    }
  }, [projectId, sourceId]);

  useEffect(() => {
    void loadJobs();
  }, [loadJobs]);

  const clipsActive = (jobs ?? []).some((j) => ACTIVE_STATUSES.has(j.status));
  useEffect(() => {
    if (!clipsActive) return;
    const timer = setInterval(() => {
      void loadJobs();
    }, 2000);
    return () => clearInterval(timer);
  }, [clipsActive, loadJobs]);

  function toggleSelected(candidateId: string) {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(candidateId)) {
        next.delete(candidateId);
      } else {
        next.add(candidateId);
      }
      return next;
    });
  }

  function selectAllCandidates() {
    if (!detail) return;
    setSelected(new Set(detail.candidates.map((cand) => cand.id)));
  }

  function clearSelectedCandidates() {
    setSelected(new Set());
  }

  function toggleQuality(jobId: string) {
    setQualityIds((prev) => {
      const next = new Set(prev);
      if (next.has(jobId)) {
        next.delete(jobId);
      } else {
        next.add(jobId);
      }
      return next;
    });
  }

  async function onGenerate() {
    if (busyClip || selected.size === 0) return;
    setBusyClip(true);
    setJobsError(null);
    try {
      await api.triggerClips(projectId, sourceId, [...selected]);
      setSelected(new Set());
      await loadJobs();
    } catch (err) {
      setJobsError(err instanceof ApiError ? err.message : "Failed to start clip generation.");
      await loadJobs();
    } finally {
      setBusyClip(false);
    }
  }

  async function onClipAction(job: ClipJob, action: "cancel" | "retry") {
    if (busyClip) return;
    setBusyClip(true);
    setJobsError(null);
    try {
      if (action === "cancel") {
        await api.cancelClip(projectId, sourceId, job.id);
      } else {
        await api.retryClip(projectId, sourceId, job.id);
      }
      await loadJobs();
    } catch (err) {
      setJobsError(err instanceof ApiError ? err.message : `Failed to ${action} clip job.`);
      await loadJobs();
    } finally {
      setBusyClip(false);
    }
  }

  async function act(fn: () => Promise<HighlightDetail>, fallback: string) {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      setDetail(await fn());
    } catch (err) {
      setError(err instanceof ApiError ? err.message : fallback);
      await load();
    } finally {
      setBusy(false);
    }
  }

  if (error && detail === null) {
    return (
      <div className="highlight-block">
        <div className="job-error">{error}</div>
        <div className="job-actions">
          <button className="btn btn-sm" onClick={() => void load()}>
            Retry
          </button>
        </div>
      </div>
    );
  }
  if (detail === null) {
    return (
      <div className="highlight-block">
        <p className="loading">Loading highlights…</p>
      </div>
    );
  }

  const phaseLabel = HIGHLIGHT_PHASES[detail.phase] ?? detail.phase;

  return (
    <div className="highlight-block">
      <div className="highlight-head">
        <span className="meta-label">Highlights</span>
        {detail.status === "COMPLETED" && detail.method && (
          <span className="highlight-method">
            {detail.method === "ai-assisted"
              ? detail.ai_candidate_count != null &&
                detail.ai_refined_count != null &&
                detail.ai_refined_count < detail.ai_candidate_count
                ? "AI-assisted (partial)"
                : "AI-assisted"
              : "Deterministic"}
          </span>
        )}
      </div>

      {error && <div className="job-error">{error}</div>}

      {detail.status === "NOT_STARTED" && (
        <>
          <p className="notice">Find the most valuable moments in this transcript for review.</p>
          <div className="job-actions">
            <button
              className="btn btn-sm"
              disabled={busy}
              onClick={() =>
                void act(() => api.triggerHighlights(projectId, sourceId), "Failed to start highlight analysis.")
              }
            >
              {busy ? "Starting…" : "Find highlights"}
            </button>
          </div>
        </>
      )}

      {ACTIVE_STATUSES.has(detail.status) && (
        <>
          <p className="notice" role="status">
            {phaseLabel}
          </p>
          <div className="job-actions">
            <button
              className="btn btn-sm"
              disabled={busy}
              onClick={() =>
                void act(() => api.cancelHighlights(projectId, sourceId), "Failed to cancel highlight analysis.")
              }
            >
              {busy ? "Cancelling…" : "Cancel analysis"}
            </button>
          </div>
        </>
      )}

      {(detail.status === "FAILED" || detail.status === "CANCELLED") && (
        <>
          {detail.error && <div className="job-error">{detail.error}</div>}
          <p className="notice">
            {detail.status === "FAILED"
              ? `Analysis stopped during: ${phaseLabel}.`
              : "Analysis was cancelled."}
          </p>
          <div className="job-actions">
            <button
              className="btn btn-sm"
              disabled={busy}
              onClick={() =>
                void act(() => api.retryHighlights(projectId, sourceId), "Failed to retry highlight analysis.")
              }
            >
              {busy ? "Retrying…" : "Retry highlights"}
            </button>
          </div>
        </>
      )}

      {detail.status === "COMPLETED" && (
        <>
          {detail.note && <p className="notice">{detail.note}</p>}
          {detail.candidates.length === 0 && !detail.note && (
            <p className="notice">No highlight candidates above the quality bar.</p>
          )}
          {detail.candidates.length > 0 && (
            <div className="job-actions">
              <button
                className="btn btn-sm"
                disabled={busyClip || selected.size === 0}
                onClick={() => void onGenerate()}
              >
                {busyClip
                  ? "Starting…"
                  : selected.size > 0
                    ? `Generate clips (${selected.size})`
                    : "Generate clips"}
              </button>
              <button
                className="btn btn-sm btn-ghost"
                disabled={busyClip || selected.size === detail.candidates.length}
                onClick={selectAllCandidates}
              >
                Select all
              </button>
              <button
                className="btn btn-sm btn-ghost"
                disabled={busyClip || selected.size === 0}
                onClick={clearSelectedCandidates}
              >
                Clear
              </button>
              <span className="row-meta">
                Tick the moments you want, then generate. Clips render at the source
                aspect ratio with the Original profile.
              </span>
            </div>
          )}
          <ol className="highlight-list">
            {detail.candidates.map((cand) => (
              <li key={cand.id} className="highlight-item">
                <div className="highlight-title-row">
                  <input
                    type="checkbox"
                    className="clip-select"
                    checked={selected.has(cand.id)}
                    onChange={() => toggleSelected(cand.id)}
                    aria-label={`Select highlight: ${cand.title}`}
                  />
                  <span className="highlight-rank">#{cand.rank}</span>
                  <span className="highlight-title">{cand.title}</span>
                  <span className="highlight-score">{Math.round(cand.score * 100)}%</span>
                </div>
                <div className="highlight-meta">
                  {formatClock(cand.start_seconds)}–{formatClock(cand.end_seconds)} ·{" "}
                  {Math.round(cand.duration_seconds)}s
                  {cand.scenes.length > 0 &&
                    ` · Scenes ${cand.scenes.map((s) => s + 1).join(", ")}`}
                  {!cand.standalone && " · needs context"}
                </div>
                <p className="highlight-rationale">{cand.rationale}</p>
                {cand.evidence.length > 0 && (
                  <details className="highlight-evidence">
                    <summary>Transcript evidence</summary>
                    {cand.evidence.map((quote, i) => (
                      <p key={i} className="highlight-quote">
                        <span className="highlight-quote-time">{formatClock(quote.start)}</span> “
                        {quote.text}”
                      </p>
                    ))}
                  </details>
                )}
              </li>
            ))}
          </ol>

          {jobsError && <div className="job-error">{jobsError}</div>}
          {jobs !== null && jobs.length > 0 && (
            <div className="clip-block">
              <div className="highlight-head">
                <span className="meta-label">Clips</span>
              </div>
              <ol className="highlight-list">
                {jobs.map((job) => {
                  const jobActive = ACTIVE_STATUSES.has(job.status);
                  const phaseLabel = CLIP_PHASES[job.phase] ?? job.phase;
                  const mediaUrl = job.media_path ? `${API_BASE}${job.media_path}` : null;
                  return (
                    <li key={job.id} className="highlight-item">
                      <div className="highlight-title-row">
                        <StatusChip status={job.status} />
                        <span className="highlight-title">{job.candidate_title}</span>
                      </div>
                      <div className="highlight-meta">
                        {formatClock(job.requested_start)}–{formatClock(job.requested_end)} ·{" "}
                        {Math.round(job.requested_duration)}s · {profileLabel(job.profile)}
                        {jobActive && ` · ${phaseLabel}`}
                        {job.status === "COMPLETED" && job.output_duration != null && (
                          <>
                            {" · actual "}
                            {formatClock(job.output_duration)}
                            {job.output_width != null &&
                              ` · ${job.output_width}×${job.output_height ?? "—"}`}
                            {job.size_bytes != null && ` · ${formatBytes(job.size_bytes)}`}
                          </>
                        )}
                      </div>
                      {job.status === "FAILED" && job.error && (
                        <div className="job-error">{job.error}</div>
                      )}
                      <div className="job-actions">
                        {jobActive && (
                          <button
                            className="btn btn-sm"
                            disabled={busyClip}
                            onClick={() => void onClipAction(job, "cancel")}
                          >
                            Cancel generation
                          </button>
                        )}
                        {(job.status === "FAILED" || job.status === "CANCELLED") && (
                          <button
                            className="btn btn-sm"
                            disabled={busyClip}
                            onClick={() => void onClipAction(job, "retry")}
                          >
                            Retry generation
                          </button>
                        )}
                        {job.status === "COMPLETED" && mediaUrl && (
                          <>
                            <button
                              className="btn btn-sm"
                              onClick={() =>
                                setPreviewId((prev) => (prev === job.id ? null : job.id))
                              }
                              aria-expanded={previewId === job.id}
                            >
                              {previewId === job.id ? "Hide preview" : "Preview"}
                            </button>
                            <button
                              className="btn btn-sm"
                              onClick={() => toggleQuality(job.id)}
                              aria-expanded={qualityIds.has(job.id)}
                            >
                              {qualityIds.has(job.id) ? "Hide quality & review" : "Quality & review"}
                            </button>
                            <a className="btn btn-sm" href={mediaUrl} download>
                              Download
                            </a>
                          </>
                        )}
                      </div>
                      {job.status === "COMPLETED" && qualityIds.has(job.id) && (
                        <ClipQualityPanel projectId={projectId} sourceId={sourceId} clipId={job.id} />
                      )}
                      {previewId === job.id && job.status === "COMPLETED" && mediaUrl && (
                        <video
                          className="clip-video"
                          controls
                          preload="metadata"
                          src={mediaUrl}
                          aria-label={`Clip preview: ${job.candidate_title}`}
                        />
                      )}
                    </li>
                  );
                })}
              </ol>
            </div>
          )}
        </>
      )}
    </div>
  );
}

export function SourceVideos({ projectId }: { projectId: string }) {
  const [sources, setSources] = useState<SourceSummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const [dragActive, setDragActive] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [expandedIds, setExpandedIds] = useState<Set<string>>(new Set());
  const [aiEnabled, setAiEnabled] = useState<boolean | null>(null);
  const sourcesAbort = useRef<AbortController | null>(null);

  useEffect(() => () => sourcesAbort.current?.abort(), []);

  const load = useCallback(async () => {
    sourcesAbort.current?.abort();
    const controller = new AbortController();
    sourcesAbort.current = controller;
    try {
      const list = await api.listSources(projectId, controller.signal);
      setSources(Array.isArray(list) ? list : []);
      setError(null);
    } catch (err) {
      if (isAbortError(err)) return;
      setError(err instanceof ApiError ? err.message : "Failed to load source videos.");
    }
  }, [projectId]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    const controller = new AbortController();
    api
      .getAiStatus(controller.signal)
      .then((status) => {
        setAiEnabled(status.enabled);
      })
      .catch((err) => {
        if (!isAbortError(err)) setAiEnabled(false);
      });
    return () => {
      controller.abort();
    };
  }, []);

  const hasActive = (sources ?? []).some((s) => ACTIVE_STATUSES.has(s.status));
  useEffect(() => {
    if (!hasActive) return;
    const timer = setInterval(() => {
      void load();
    }, 2000);
    return () => clearInterval(timer);
  }, [hasActive, load]);

  async function handleUploadFile(file: File | undefined) {
    if (!file || uploading) return;
    setUploading(true);
    setError(null);
    try {
      await api.uploadSource(projectId, file);
      await load();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to upload the source video.");
    } finally {
      setUploading(false);
    }
  }

  function onUpload(event: React.ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    event.target.value = "";
    void handleUploadFile(file);
  }

  function onDropUpload(event: React.DragEvent) {
    event.preventDefault();
    setDragActive(false);
    void handleUploadFile(event.dataTransfer.files?.[0]);
  }

  async function onCancel(source: SourceSummary) {
    if (busyId) return;
    setBusyId(source.id);
    setError(null);
    try {
      await api.cancelSource(projectId, source.id);
      await load();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to cancel processing.");
    } finally {
      setBusyId(null);
    }
  }

  async function onRetry(source: SourceSummary) {
    if (busyId) return;
    setBusyId(source.id);
    setError(null);
    try {
      await api.retrySource(projectId, source.id);
      await load();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to retry processing.");
    } finally {
      setBusyId(null);
    }
  }

  function toggleExpanded(sourceId: string) {
    setExpandedIds((prev) => {
      const next = new Set(prev);
      if (next.has(sourceId)) {
        next.delete(sourceId);
      } else {
        next.add(sourceId);
      }
      return next;
    });
  }

  return (
    <section className="panel" aria-label="Source videos">
      <div className="panel-title">
        <h2>Source videos</h2>
        <div
          className={`upload-drop${dragActive ? " upload-drop-active" : ""}`}
          onDragOver={(event) => {
            event.preventDefault();
            setDragActive(true);
          }}
          onDragLeave={() => setDragActive(false)}
          onDrop={onDropUpload}
        >
          <label className="btn btn-sm upload-button">
            {uploading ? "Uploading…" : "Upload video"}
            <input
              type="file"
              accept="video/*,.mkv,.mov,.webm"
              onChange={onUpload}
              disabled={uploading}
              className="visually-hidden"
              aria-label="Upload source video"
            />
          </label>
          <span className="field-hint">or drop a video file here</span>
        </div>
      </div>
      <p className="notice" style={{ marginBottom: 12 }}>
        Upload a video you own or are authorized to process. E2MC analyzes it locally —
        transcribe, find scenes and highlight moments, generate clips, then check quality
        and approve them. Local file upload is supported today; importing from a web link
        is not available yet.
      </p>

      {aiEnabled === true && (
        <p className="notice" style={{ marginBottom: 12 }}>
          Extracted audio is sent to the configured transcription provider.
        </p>
      )}

      {error && (
        <div className="error-banner" role="alert">
          <span>{error}</span>
          <button className="btn btn-sm btn-ghost" onClick={() => void load()}>
            Retry
          </button>
        </div>
      )}

      {sources === null && !error && <p className="loading">Loading source videos…</p>}

      {sources !== null && sources.length === 0 && (
        <div className="empty">
          <div className="empty-title">No source videos yet</div>
          <p>Upload a video you own or are authorized to process to analyze its transcript and scenes.</p>
        </div>
      )}

      {sources !== null &&
        sources.map((source) => {
          const expanded = expandedIds.has(source.id);
          const phaseLabel = PHASE_LABELS[source.phase] ?? source.phase;
          return (
            <div className="job-row" key={source.id}>
              <button
                type="button"
                className="job-toggle"
                aria-expanded={expanded}
                aria-label={`${source.filename}, ${source.status}${expanded ? ", collapse" : ", expand"}`}
                onClick={() => toggleExpanded(source.id)}
              >
                <StatusChip status={source.status} />
                <span className="job-render-no" title={source.filename}>
                  {source.filename}
                </span>
                <span className="job-toggle-time">
                  {ACTIVE_STATUSES.has(source.status)
                    ? phaseLabel
                    : source.duration_seconds != null
                      ? `${source.duration_seconds}s`
                      : formatBytes(source.size_bytes)}
                </span>
                <span className="job-chevron" aria-hidden="true">
                  {expanded ? "▾" : "▸"}
                </span>
              </button>

              {expanded && (
                <div className="job-details">
                  <div className="meta-grid">
                    <div>
                      <div className="meta-label">Size</div>
                      <div className="meta-value">{formatBytes(source.size_bytes)}</div>
                    </div>
                    <div>
                      <div className="meta-label">Added</div>
                      <div className="meta-value">{formatDate(source.created_at)}</div>
                    </div>
                    {source.width != null && (
                      <div>
                        <div className="meta-label">Video</div>
                        <div className="meta-value">
                          {source.width}×{source.height ?? "—"}
                        </div>
                      </div>
                    )}
                    <div>
                      <div className="meta-label">Scenes</div>
                      <div className="meta-value">{source.scene_count ?? "—"}</div>
                    </div>
                    <div>
                      <div className="meta-label">Transcript</div>
                      <div className="meta-value">
                        {source.transcript_status === "ok"
                          ? `${source.transcript_segments ?? 0} segments`
                          : source.transcript_status === "unavailable"
                            ? "Unavailable"
                            : "—"}
                      </div>
                    </div>
                  </div>
                  {source.status === "FAILED" && source.error && (
                    <div className="job-error">{source.error}</div>
                  )}
                  {source.status === "FAILED" && (
                    <p className="notice" style={{ marginTop: 8 }}>
                      Processing stopped during: {phaseLabel}. Your video is safe — retrying resumes from the
                      last completed step.
                    </p>
                  )}
                  <div className="job-actions">
                    {ACTIVE_STATUSES.has(source.status) && (
                      <button
                        className="btn btn-sm"
                        onClick={() => void onCancel(source)}
                        disabled={busyId === source.id}
                      >
                        {busyId === source.id ? "Cancelling…" : "Cancel processing"}
                      </button>
                    )}
                    {(source.status === "FAILED" || source.status === "CANCELLED") && (
                      <button
                        className="btn btn-sm"
                        onClick={() => void onRetry(source)}
                        disabled={busyId === source.id}
                      >
                        {busyId === source.id ? "Retrying…" : "Retry processing"}
                      </button>
                    )}
                  </div>
                  {source.status === "COMPLETED" && (
                    <HighlightPanel projectId={projectId} sourceId={source.id} />
                  )}
                </div>
              )}
            </div>
          );
        })}
    </section>
  );
}
