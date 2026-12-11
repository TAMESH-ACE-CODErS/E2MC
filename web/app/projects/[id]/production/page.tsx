"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { JobHistory } from "@/components/JobHistory";
import { Notice } from "@/components/Notice";
import { PreflightPanel } from "@/components/PreflightPanel";
import { SourceVideos } from "@/components/SourceVideos";
import { ProjectNav } from "@/components/ProjectNav";
import { Shell } from "@/components/Shell";
import { StatusChip } from "@/components/StatusChip";
import { api, ApiError, isAbortError } from "@/lib/api";
import { formatDate } from "@/lib/format";
import type { Job, Preflight, Project, SceneList } from "@/lib/types";

const ACTIVE_JOB_STATUSES = ["QUEUED", "RUNNING"];

export default function ProductionPage() {
  const { id } = useParams<{ id: string }>();
  const [project, setProject] = useState<Project | null>(null);
  const [scenes, setScenes] = useState<SceneList | null>(null);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [preflight, setPreflight] = useState<Preflight | null>(null);
  const [notFound, setNotFound] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [rendering, setRendering] = useState(false);
  const [savingShort, setSavingShort] = useState(false);
  const [retryingId, setRetryingId] = useState<string | null>(null);
  const [shortSource, setShortSource] = useState("");
  const [shortDuration, setShortDuration] = useState("6");

  const loadProject = useCallback(async () => {
    try {
      const [nextProject, nextScenes] = await Promise.all([api.getProject(id), api.listScenes(id)]);
      setProject(nextProject);
      setScenes(nextScenes);
      const short = (nextProject.document as { short?: { source_scene_id?: string; duration_seconds?: number } })
        .short;
      setShortSource(short?.source_scene_id ?? nextScenes.short_source_scene_id ?? "");
      setShortDuration(String(short?.duration_seconds ?? 6));
      setError(null);
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) {
        setNotFound(true);
      } else {
        setError(err instanceof ApiError ? err.message : "Failed to load production settings.");
      }
    } finally {
      setLoading(false);
    }
  }, [id]);

  const jobsAbort = useRef<AbortController | null>(null);

  useEffect(() => () => jobsAbort.current?.abort(), []);

  const loadJobs = useCallback(async () => {
    jobsAbort.current?.abort();
    const controller = new AbortController();
    jobsAbort.current = controller;
    try {
      setJobs(await api.listJobs(id, controller.signal));
    } catch (err) {
      if (isAbortError(err)) return;
      /* job history errors are non-fatal; rendering controls stay usable */
    }
  }, [id]);

  const loadPreflight = useCallback(async () => {
    try {
      const data = await api.getPreflight(id);
      setPreflight({
        ready: Boolean(data?.ready),
        blocking: Array.isArray(data?.blocking) ? data.blocking : [],
        warnings: Array.isArray(data?.warnings) ? data.warnings : [],
        scenes: Array.isArray(data?.scenes) ? data.scenes : [],
      });
    } catch {
      setPreflight(null);
    }
  }, [id]);

  useEffect(() => {
    void loadProject();
    void loadJobs();
    void loadPreflight();
  }, [loadProject, loadJobs, loadPreflight]);

  const hasActiveJob = jobs.some((job) => ACTIVE_JOB_STATUSES.includes(job.status));

  useEffect(() => {
    if (!hasActiveJob) return;
    const timer = setInterval(() => {
      void loadJobs();
    }, 1500);
    return () => clearInterval(timer);
  }, [hasActiveJob, loadJobs]);

  const document = (project?.document ?? {}) as {
    documentary?: { duration_seconds?: number; width?: number; height?: number };
    short?: { duration_seconds?: number; width?: number; height?: number; source_scene_id?: string };
    audio?: { source?: string };
    scenes?: Array<{ subtitle?: string }>;
  };

  const sourceScene = useMemo(
    () => scenes?.scenes.find((scene) => scene.id === shortSource),
    [scenes, shortSource],
  );
  const maxShortDuration = sourceScene?.duration_seconds ?? 0;
  const durationValue = Number(shortDuration);
  const durationValid = Number.isFinite(durationValue) && durationValue > 0;
  const savedSource = document.short?.source_scene_id ?? "";
  const savedDuration = document.short?.duration_seconds ?? 6;
  const shortDirty =
    shortSource !== savedSource ||
    (durationValid && Math.abs(durationValue - savedDuration) > 0.001);

  const archived = project?.status === "ARCHIVED";
  const blocked = preflight !== null && !preflight.ready;
  const renderDisabled = rendering || hasActiveJob || archived || blocked;
  const renderDisabledReason = archived
    ? "Archived projects cannot render"
    : blocked
      ? "Resolve the blocking preflight issues first"
      : undefined;

  async function onRender() {
    if (rendering || hasActiveJob) return;
    setRendering(true);
    setError(null);
    try {
      const job = await api.submitRender(id);
      setNotice(`Render submitted (job ${job.id.slice(0, 8)}).`);
      await loadJobs();
      void loadPreflight();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to submit render.");
    } finally {
      setRendering(false);
    }
  }

  async function onRetry(job: Job) {
    setRetryingId(job.id);
    setError(null);
    try {
      const next = await api.submitRender(id);
      setNotice(`Retry submitted (job ${next.id.slice(0, 8)}).`);
      await loadJobs();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to retry the render.");
    } finally {
      setRetryingId(null);
    }
  }

  async function onSaveShort(event: React.FormEvent) {
    event.preventDefault();
    if (savingShort) return;
    if (!durationValid) {
      setError("Short duration must be a positive number of seconds.");
      return;
    }
    setSavingShort(true);
    setError(null);
    try {
      const updated = await api.updateShortSettings(id, {
        source_scene_id: shortSource,
        duration_seconds: durationValue,
      });
      setProject(updated);
      const saved = (updated.document as { short?: { duration_seconds?: number; source_scene_id?: string } }).short;
      setShortSource(saved?.source_scene_id ?? shortSource);
      setShortDuration(String(saved?.duration_seconds ?? durationValue));
      setScenes(await api.listScenes(id));
      void loadPreflight();
      if (saved?.duration_seconds != null && saved.duration_seconds < durationValue) {
        setNotice(`Short settings saved. Duration adjusted to ${saved.duration_seconds}s to fit the scene.`);
      } else {
        setNotice("Short output settings saved.");
      }
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to save the short output settings.");
    } finally {
      setSavingShort(false);
    }
  }

  if (notFound) {
    return (
      <Shell>
        <div className="list">
          <div className="empty">
            <div className="empty-title">Project not found</div>
            <p>This project does not exist or was permanently deleted.</p>
            <p style={{ marginTop: 12 }}>
              <Link href="/">← Back to Projects</Link>
            </p>
          </div>
        </div>
      </Shell>
    );
  }

  if (loading && !project && !error) {
    return (
      <Shell>
        <div className="loading">Loading production workspace…</div>
      </Shell>
    );
  }

  return (
    <Shell>
      <div className="breadcrumb">
        <Link href="/">Projects</Link> / <Link href={`/projects/${id}`}>{project?.name ?? "Project"}</Link> /
        Production
      </div>
      <div className="page-head">
        <div>
          <h1>Production</h1>
          <p className="page-sub">
            Render the documentary and short, review past outputs, and tune the vertical cut
            {project ? ` · updated ${formatDate(project.updated_at)}` : ""}
          </p>
        </div>
        <div className="row-actions">
          {project && <StatusChip status={project.status} />}
          <button
            className="btn btn-primary"
            onClick={() => void onRender()}
            disabled={renderDisabled}
            title={renderDisabledReason}
          >
            {hasActiveJob ? "Rendering…" : rendering ? "Submitting…" : "Render"}
          </button>
        </div>
      </div>
      <ProjectNav projectId={id} />

      {notice && <Notice message={notice} onDismiss={() => setNotice(null)} />}
      {error && (
        <div className="error-banner" role="alert">
          <span>{error}</span>
          <button className="btn btn-sm btn-ghost" onClick={() => void loadProject()}>
            Retry
          </button>
        </div>
      )}

      {archived && (
        <p className="notice" style={{ marginBottom: 12 }}>
          This project is archived. Restore it from the overview page to submit new renders.
        </p>
      )}

      <div className="production-grid">
        <div className="production-main">
          <SourceVideos projectId={id} />

          <section className="panel">
            <div className="panel-title">
              <h2>Preflight</h2>
              <button className="btn btn-sm" onClick={() => void loadPreflight()}>
                Recheck
              </button>
            </div>
            <PreflightPanel preflight={preflight} />
          </section>

          <section className="panel">
            <div className="panel-title">
              <h2>Render history</h2>
              <span className="row-meta">
                {jobs.length} {jobs.length === 1 ? "job" : "jobs"}
              </span>
            </div>
            {jobs.length === 0 ? (
              <div className="empty">
                <div className="empty-title">No renders yet</div>
                <p>Submit a render to produce the documentary and short. Past renders are kept per job.</p>
              </div>
            ) : (
              <JobHistory jobs={jobs} onRetry={onRetry} retryingId={retryingId} />
            )}
          </section>
        </div>

        <aside className="production-side" aria-label="Render settings">
          <section className="panel">
            <div className="panel-title">
              <h2>Render plan</h2>
            </div>
            <div className="meta-grid">
              <div>
                <div className="meta-label">Documentary</div>
                <div className="meta-value">
                  {document.documentary?.width ?? 1920}×{document.documentary?.height ?? 1080} ·{" "}
                  {document.documentary?.duration_seconds ?? 0}s
                </div>
              </div>
              <div>
                <div className="meta-label">Short</div>
                <div className="meta-value">
                  {document.short?.width ?? 1080}×{document.short?.height ?? 1920} ·{" "}
                  {document.short?.duration_seconds ?? 0}s
                </div>
              </div>
              <div>
                <div className="meta-label">Scenes</div>
                <div className="meta-value">{scenes?.scenes.length ?? document.scenes?.length ?? 0}</div>
              </div>
              <div>
                <div className="meta-label">Audio</div>
                <div className="meta-value" title={document.audio?.source === "generated" ? "Generated (offline)" : undefined}>
                  {document.audio?.source === "generated" ? "Generated" : "—"}
                </div>
              </div>
              <div>
                <div className="meta-label">Subtitles</div>
                <div className="meta-value">
                  {document.scenes?.filter((scene) => (scene.subtitle ?? "").trim()).length ?? 0} of{" "}
                  {document.scenes?.length ?? 0} scenes
                </div>
              </div>
              <div>
                <div className="meta-label">Outputs</div>
                <div className="meta-value">Documentary + Short</div>
              </div>
            </div>
            <p className="notice" style={{ marginTop: 12 }}>
              Each render writes to its own job folder, so earlier outputs are never overwritten.{" "}
              <Link href={`/projects/${id}/storyboard`}>Edit scenes in the storyboard</Link>.
            </p>
          </section>

          <section className="panel">
            <div className="panel-title">
              <h2>Short output</h2>
              <Link className="btn btn-sm btn-ghost" href={`/projects/${id}/storyboard`}>
                Edit scenes
              </Link>
            </div>
            <form onSubmit={onSaveShort}>
              <div className="field">
                <label htmlFor="short-source">Source scene</label>
                <select
                  id="short-source"
                  className="input"
                  value={shortSource}
                  onChange={(event) => {
                    const nextId = event.target.value;
                    setShortSource(nextId);
                    const next = scenes?.scenes.find((scene) => scene.id === nextId);
                    if (next && Number(shortDuration) > next.duration_seconds) {
                      setShortDuration(String(next.duration_seconds));
                    }
                  }}
                  disabled={!scenes || scenes.scenes.length === 0}
                >
                  {scenes?.scenes.map((scene, index) => (
                    <option key={scene.id} value={scene.id}>
                      {scene.id} — {scene.title || `Scene ${index + 1}`} ({scene.duration_seconds}s)
                    </option>
                  ))}
                </select>
                <p className="field-hint">The vertical short is cut from this scene.</p>
              </div>

              <div className="field">
                <label htmlFor="short-duration">Duration (seconds)</label>
                <input
                  id="short-duration"
                  className="input"
                  type="number"
                  min="0.5"
                  step="0.5"
                  value={shortDuration}
                  onChange={(event) => setShortDuration(event.target.value)}
                  aria-describedby="short-duration-hint"
                />
                <p className="field-hint" id="short-duration-hint">
                  {maxShortDuration > 0
                    ? `This scene is ${maxShortDuration}s long. Longer values are clamped to fit.`
                    : "Choose a source scene to see its maximum duration."}
                </p>
              </div>

              <button
                className="btn btn-primary btn-sm"
                type="submit"
                disabled={savingShort || !shortDirty || !durationValid || !shortSource}
              >
                {savingShort ? "Saving…" : "Save short settings"}
              </button>
            </form>
          </section>
        </aside>
      </div>
    </Shell>
  );
}
