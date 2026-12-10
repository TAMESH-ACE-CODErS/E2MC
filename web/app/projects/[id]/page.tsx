"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import { Notice } from "@/components/Notice";
import { ProjectNav } from "@/components/ProjectNav";
import { Shell } from "@/components/Shell";
import { StatusChip } from "@/components/StatusChip";
import { api, ApiError, mediaUrl } from "@/lib/api";
import { formatDate } from "@/lib/format";
import type { Job, Preflight, Project } from "@/lib/types";

const ACTIVE_JOB_STATUSES = ["QUEUED", "RUNNING"];

function sceneSummary(project: Project): string {
  const document = project.document as {
    scenes?: unknown[];
    documentary?: { duration_seconds?: number };
  };
  const scenes = Array.isArray(document?.scenes) ? document.scenes.length : 0;
  const duration = document?.documentary?.duration_seconds ?? 0;
  return `${scenes} scenes · ${duration}s documentary`;
}

export default function ProjectPage() {
  const { id } = useParams<{ id: string }>();
  const [project, setProject] = useState<Project | null>(null);
  const [notFound, setNotFound] = useState(false);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [nameDraft, setNameDraft] = useState("");
  const [descriptionDraft, setDescriptionDraft] = useState("");
  const [documentDraft, setDocumentDraft] = useState("");
  const [documentError, setDocumentError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [renaming, setRenaming] = useState(false);
  const [rendering, setRendering] = useState(false);
  const [mediaStatus, setMediaStatus] = useState<Record<string, boolean>>({});
  const [preflight, setPreflight] = useState<Preflight | null>(null);

  const loadProject = useCallback(async () => {
    try {
      const p = await api.getProject(id);
      setProject(p);
      setNameDraft(p.name);
      setDescriptionDraft(p.description);
      setDocumentDraft(JSON.stringify(p.document, null, 2));
      setError(null);
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) {
        setNotFound(true);
      } else {
        setError(err instanceof ApiError ? err.message : "Failed to load project.");
      }
    }
  }, [id]);

  const loadJobs = useCallback(async () => {
    try {
      setJobs(await api.listJobs(id));
    } catch {
      /* job list errors are non-fatal; the project view stays usable */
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
      /* preflight is advisory in the UI; the backend still validates submission */
    }
  }, [id]);

  useEffect(() => {
    void loadProject();
    void loadJobs();
    void loadPreflight();
  }, [loadProject, loadJobs, loadPreflight]);

  const hasActiveJob = jobs.some((job) => ACTIVE_JOB_STATUSES.includes(job.status));

  const draftSummary = (() => {
    try {
      const parsed = JSON.parse(documentDraft) as {
        scenes?: unknown[];
        documentary?: { duration_seconds?: number };
      };
      const scenes = Array.isArray(parsed.scenes) ? parsed.scenes.length : 0;
      const duration = parsed.documentary?.duration_seconds ?? 0;
      return { valid: true, text: `${scenes} scenes · ${duration}s · valid JSON` };
    } catch {
      return { valid: false, text: "invalid JSON" };
    }
  })();

  useEffect(() => {
    if (!hasActiveJob) return;
    const timer = setInterval(async () => {
      try {
        setJobs(await api.listJobs(id));
      } catch {
        /* keep polling through transient failures */
      }
    }, 1500);
    return () => clearInterval(timer);
  }, [hasActiveJob, id]);

  // Check that completed exports actually exist on disk before offering them.
  useEffect(() => {
    const refs = jobs
      .flatMap((job) => [job.output_documentary, job.output_short])
      .filter((ref): ref is string => ref != null && !(ref in mediaStatus));
    for (const ref of refs) {
      fetch(mediaUrl(ref), { method: "HEAD" })
        .then((response) => setMediaStatus((prev) => ({ ...prev, [ref]: response.ok })))
        .catch(() => setMediaStatus((prev) => ({ ...prev, [ref]: false })));
    }
  }, [jobs, mediaStatus]);

  async function onSaveDetails(event: React.FormEvent) {
    event.preventDefault();
    if (!nameDraft.trim() || renaming) return;
    setRenaming(true);
    try {
      const updated = await api.updateProject(id, {
        name: nameDraft.trim(),
        description: descriptionDraft,
      });
      setProject(updated);
      setNotice("Project details saved.");
      setError(null);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to save project details.");
    } finally {
      setRenaming(false);
    }
  }

  async function onSaveDocument() {
    if (saving) return;
    setSaving(true);
    setDocumentError(null);
    try {
      const parsed = JSON.parse(documentDraft);
      const updated = await api.updateProject(id, { document: parsed });
      setProject(updated);
      setDocumentDraft(JSON.stringify(updated.document, null, 2));
      setNotice("Storyboard saved.");
      void loadPreflight();
    } catch (err) {
      if (err instanceof SyntaxError) {
        setDocumentError("Storyboard is not valid JSON: " + err.message);
      } else {
        setDocumentError(err instanceof ApiError ? err.message : "Failed to save storyboard.");
      }
    } finally {
      setSaving(false);
    }
  }

  async function onRender() {
    if (rendering) return;
    setRendering(true);
    try {
      const job = await api.submitRender(id);
      setNotice(`Render submitted (job ${job.id.slice(0, 8)}).`);
      await loadJobs();
      setError(null);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to submit render.");
    } finally {
      setRendering(false);
    }
  }

  async function onArchive() {
    if (!project || !window.confirm(`Archive project "${project.name}"?`)) return;
    try {
      await api.archiveProject(id);
      window.location.href = "/";
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to archive project.");
    }
  }

  async function onRestore() {
    try {
      const updated = await api.updateProject(id, { status: "ACTIVE" });
      setProject(updated);
      setNotice("Project restored.");
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to restore project.");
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

  if (!project && !error) {
    return (
      <Shell>
        <div className="loading">Loading project…</div>
      </Shell>
    );
  }

  return (
    <Shell>
      <div className="breadcrumb">
        <Link href="/">Projects</Link> / {project?.name ?? "Project"}
      </div>
      <div className="page-head">
        <div>
          <h1>{project?.name ?? "Project"}</h1>
          {project && <p className="page-sub">{sceneSummary(project)} · created {formatDate(project.created_at)}</p>}
        </div>
        <div className="row-actions">
          {project && <StatusChip status={project.status} />}
          {project && project.status === "ACTIVE" && (
            <button className="btn btn-sm btn-danger" onClick={onArchive}>
              Archive
            </button>
          )}
          {project && project.status === "ARCHIVED" && (
            <button className="btn btn-sm" onClick={onRestore}>
              Restore
            </button>
          )}
        </div>
      </div>

      {notice && <Notice message={notice} onDismiss={() => setNotice(null)} />}
      {error && (
        <div className="error-banner" role="alert">
          <span>{error}</span>
          <button className="btn btn-sm btn-ghost" onClick={() => void loadProject()}>
            Retry
          </button>
        </div>
      )}
      <ProjectNav projectId={id} />

      {project && (
        <div className="detail-grid">
          <div>
            <section className="panel">
              <div className="panel-title">
                <h2>Storyboard</h2>
                <button className="btn btn-sm" onClick={onSaveDocument} disabled={saving}>
                  {saving ? "Saving…" : "Save storyboard"}
                </button>
              </div>
              <textarea
                className="textarea"
                spellCheck={false}
                value={documentDraft}
                onChange={(e) => setDocumentDraft(e.target.value)}
                rows={22}
                aria-label="Storyboard JSON"
              />
              <div className="editor-toolbar">
                <span className={draftSummary.valid ? undefined : "draft-invalid"}>
                  Draft: {draftSummary.text}
                </span>
                <span>{documentDraft.length} characters</span>
              </div>
              {documentError && (
                <div className="error-banner" role="alert" style={{ marginTop: 8, marginBottom: 0 }}>
                  {documentError}
                </div>
              )}
              <p className="notice" style={{ marginTop: 8 }}>
                The storyboard schema is validated by the backend on save.
              </p>
            </section>
          </div>

          <div>
            <section className="panel">
              <div className="panel-title">
                <h2>Project</h2>
              </div>
              <div className="meta-grid">
                <div>
                  <div className="meta-label">Status</div>
                  <div className="meta-value">{project.status}</div>
                </div>
                <div>
                  <div className="meta-label">Project ID</div>
                  <div className="meta-value" title={project.id}>
                    {project.id.slice(0, 12)}…
                  </div>
                </div>
                <div>
                  <div className="meta-label">Created</div>
                  <div className="meta-value">{formatDate(project.created_at)}</div>
                </div>
                <div>
                  <div className="meta-label">Updated</div>
                  <div className="meta-value">{formatDate(project.updated_at)}</div>
                </div>
              </div>
              <form onSubmit={onSaveDetails}>
                <div className="field" style={{ marginBottom: 10 }}>
                  <label htmlFor="project-title">Name</label>
                  <input
                    id="project-title"
                    className="input"
                    value={nameDraft}
                    onChange={(e) => setNameDraft(e.target.value)}
                    maxLength={200}
                    required
                  />
                </div>
                <div className="field" style={{ marginBottom: 10 }}>
                  <label htmlFor="project-description">Description</label>
                  <input
                    id="project-description"
                    className="input"
                    value={descriptionDraft}
                    onChange={(e) => setDescriptionDraft(e.target.value)}
                    placeholder="Optional"
                  />
                </div>
                <button className="btn btn-sm" type="submit" disabled={renaming || !nameDraft.trim()}>
                  {renaming ? "Saving…" : "Save details"}
                </button>
              </form>
            </section>

            <section className="panel">
              <div className="panel-title">
                <h2>Production</h2>
                <button
                  className="btn btn-primary btn-sm"
                  onClick={onRender}
                  disabled={rendering || hasActiveJob || project.status !== "ACTIVE" || (preflight !== null && !preflight.ready)}
                  title={
                    project.status !== "ACTIVE"
                      ? "Archived projects cannot render"
                      : preflight !== null && !preflight.ready
                        ? "Resolve the blocking preflight issues first"
                        : undefined
                  }
                >
                  {hasActiveJob ? "Rendering…" : rendering ? "Submitting…" : "Render"}
                </button>
              </div>

              {project.status === "ARCHIVED" && (
                <p className="notice" style={{ marginBottom: 10 }}>
                  This project is archived. Restore it to submit new renders.
                </p>
              )}

              <div className="meta-grid">
                <div>
                  <div className="meta-label">Outputs</div>
                  <div className="meta-value">Documentary + Short</div>
                </div>
                <div>
                  <div className="meta-label">Audio</div>
                  <div className="meta-value">Generated (offline)</div>
                </div>
                <div>
                  <div className="meta-label">Subtitles</div>
                  <div className="meta-value">
                    {(project.document as { scenes?: Array<{ subtitle?: string }> })?.scenes?.filter(
                      (s) => (s.subtitle ?? "").trim(),
                    ).length ?? 0}{" "}
                    scenes
                  </div>
                </div>
                <div>
                  <div className="meta-label">Duration</div>
                  <div className="meta-value">
                    {(project.document as { documentary?: { duration_seconds?: number } })?.documentary
                      ?.duration_seconds ?? 0}
                    s
                  </div>
                </div>
              </div>

              {preflight && (
                <div className="preflight" aria-live="polite">
                  <div className="preflight-head">
                    <span className={`chip chip-${preflight.ready ? "completed" : "failed"}`}>
                      {preflight.ready ? "Ready" : "Blocked"}
                    </span>
                    <span className="row-meta">
                      {preflight.scenes.filter((s) => s.status === "READY").length}/{preflight.scenes.length} scenes
                      ready
                    </span>
                  </div>
                  {preflight.blocking.length > 0 && (
                    <ul className="preflight-list preflight-blocking">
                      {preflight.blocking.map((item) => (
                        <li key={item}>{item}</li>
                      ))}
                    </ul>
                  )}
                  {preflight.warnings.length > 0 && (
                    <ul className="preflight-list preflight-warning">
                      {preflight.warnings.map((item) => (
                        <li key={item}>{item}</li>
                      ))}
                    </ul>
                  )}
                </div>
              )}

              {jobs.length === 0 && <p className="notice">No render jobs yet. Submit one to produce the videos.</p>}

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
                    {(job.output_documentary || job.output_short) && (
                      <div className="job-outputs">
                        {job.output_documentary &&
                          (mediaStatus[job.output_documentary] === false ? (
                            <span className="job-output-missing">Documentary export unavailable on disk</span>
                          ) : (
                            <a href={mediaUrl(job.output_documentary)} target="_blank" rel="noreferrer">
                              Documentary (MP4)
                            </a>
                          ))}
                        {job.output_short &&
                          (mediaStatus[job.output_short] === false ? (
                            <span className="job-output-missing">Short export unavailable on disk</span>
                          ) : (
                            <a href={mediaUrl(job.output_short)} target="_blank" rel="noreferrer">
                              Short vertical (MP4)
                            </a>
                          ))}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            </section>
          </div>
        </div>
      )}
    </Shell>
  );
}
