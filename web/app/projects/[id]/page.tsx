"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";

import { Notice } from "@/components/Notice";
import { ProjectNav } from "@/components/ProjectNav";
import { Shell } from "@/components/Shell";
import { StatusChip } from "@/components/StatusChip";
import { api, ApiError, isAbortError } from "@/lib/api";
import { formatDate } from "@/lib/format";
import type { Project, Script } from "@/lib/types";

type SourcesSummary =
  | { kind: "loading" }
  | { kind: "error" }
  | { kind: "ready"; total: number; processing: number; ready: number };

function sceneSummary(project: Project): string {
  const document = project.document as {
    scenes?: unknown[];
    documentary?: { duration_seconds?: number };
  };
  const scenes = Array.isArray(document?.scenes) ? document.scenes.length : 0;
  const duration = document?.documentary?.duration_seconds ?? 0;
  return `${scenes} scenes · ${duration}s documentary`;
}

const SCRIPT_STATUS_LABELS: Record<string, string> = {
  DRAFT: "Draft",
  IN_REVIEW: "In review",
  APPROVED: "Approved",
};

export default function ProjectPage() {
  const { id } = useParams<{ id: string }>();
  const [project, setProject] = useState<Project | null>(null);
  const [script, setScript] = useState<Script | null>(null);
  const [notFound, setNotFound] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [nameDraft, setNameDraft] = useState("");
  const [descriptionDraft, setDescriptionDraft] = useState("");
  const [documentDraft, setDocumentDraft] = useState("");
  const [documentError, setDocumentError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [renaming, setRenaming] = useState(false);
  const [sourcesSummary, setSourcesSummary] = useState<SourcesSummary>({ kind: "loading" });
  const sourcesAbort = useRef<AbortController | null>(null);

  useEffect(() => () => sourcesAbort.current?.abort(), []);

  const loadProject = useCallback(async () => {
    try {
      const p = await api.getProject(id);
      setProject(p);
      setNameDraft(p.name);
      setDescriptionDraft(p.description);
      setDocumentDraft(JSON.stringify(p.document, null, 2));
      setError(null);
      try {
        setScript(await api.getScript(id));
      } catch {
        setScript(null); // No script yet is a normal state, not an error.
      }
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) {
        setNotFound(true);
      } else {
        setError(err instanceof ApiError ? err.message : "Failed to load project.");
      }
    }
  }, [id]);

  useEffect(() => {
    void loadProject();
  }, [loadProject]);

  // Creator Studio card state, derived from the real sources response.
  // A failed load reports "unavailable" — never dressed up as zero.
  const loadSourcesSummary = useCallback(async () => {
    sourcesAbort.current?.abort();
    const controller = new AbortController();
    sourcesAbort.current = controller;
    try {
      const list = await api.listSources(id, controller.signal);
      if (!Array.isArray(list)) {
        setSourcesSummary({ kind: "error" });
        return;
      }
      setSourcesSummary({
        kind: "ready",
        total: list.length,
        processing: list.filter((s) => s.status === "QUEUED" || s.status === "RUNNING").length,
        ready: list.filter((s) => s.status === "COMPLETED").length,
      });
    } catch (err) {
      if (isAbortError(err)) return;
      setSourcesSummary({ kind: "error" });
    }
  }, [id]);

  useEffect(() => {
    void loadSourcesSummary();
  }, [loadSourcesSummary]);

  const studioMeta =
    sourcesSummary.kind === "loading"
      ? "Loading source status…"
      : sourcesSummary.kind === "error"
        ? "Source status unavailable"
        : sourcesSummary.total === 0
          ? "No source videos yet"
          : `${sourcesSummary.total} source ${sourcesSummary.total === 1 ? "video" : "videos"} · ${
              sourcesSummary.ready
            } ready${sourcesSummary.processing > 0 ? ` · ${sourcesSummary.processing} processing` : ""}`;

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

  const documentStats = (() => {
    const doc = (project?.document ?? {}) as {
      scenes?: unknown[];
      documentary?: { duration_seconds?: number };
      short?: { duration_seconds?: number; source_scene_id?: string };
    };
    return {
      scenes: Array.isArray(doc.scenes) ? doc.scenes.length : 0,
      documentarySeconds: doc.documentary?.duration_seconds ?? 0,
      shortSeconds: doc.short?.duration_seconds ?? 0,
      shortSource: doc.short?.source_scene_id ?? "",
    };
  })();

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
                <h2>Workspace</h2>
              </div>
              <div className="workspace-cards">
                <Link className="workspace-card" href={`/projects/${id}/create`}>
                  <span className="workspace-card-title">Creator Studio</span>
                  <span className="workspace-card-meta">{studioMeta}</span>
                  <span className="workspace-card-desc">
                    Upload footage, find highlights, generate clips, and review them.
                  </span>
                </Link>
                <Link className="workspace-card" href={`/projects/${id}/script`}>
                  <span className="workspace-card-title">Script</span>
                  <span className="workspace-card-meta">
                    {script
                      ? `${SCRIPT_STATUS_LABELS[script.status] ?? script.status} · ${script.word_count} words`
                      : "Not started"}
                  </span>
                  <span className="workspace-card-desc">
                    {script ? "Continue narration and sections." : "Write the narration for this video."}
                  </span>
                </Link>
                <Link className="workspace-card" href={`/projects/${id}/storyboard`}>
                  <span className="workspace-card-title">Storyboard</span>
                  <span className="workspace-card-meta">
                    {documentStats.scenes} scenes · {documentStats.documentarySeconds}s total
                    {documentStats.shortSource ? ` · short from ${documentStats.shortSource}` : ""}
                  </span>
                  <span className="workspace-card-desc">Edit scenes, visuals and subtitles.</span>
                </Link>
                <Link className="workspace-card" href={`/projects/${id}/assets`}>
                  <span className="workspace-card-title">Assets</span>
                  <span className="workspace-card-meta">Project images</span>
                  <span className="workspace-card-desc">Upload and reuse project images.</span>
                </Link>
                <Link className="workspace-card" href={`/projects/${id}/production`}>
                  <span className="workspace-card-title">Production</span>
                  <span className="workspace-card-meta">
                    Documentary {documentStats.documentarySeconds}s · Short {documentStats.shortSeconds}s
                  </span>
                  <span className="workspace-card-desc">Render, review outputs, tune the short.</span>
                </Link>
                <Link className="workspace-card" href={`/projects/${id}/automations`}>
                  <span className="workspace-card-title">Automation</span>
                  <span className="workspace-card-meta">Saved profile settings</span>
                  <span className="workspace-card-desc">
                    Configure reusable settings for future automated runs. Profiles don’t
                    execute anything yet.
                  </span>
                </Link>
              </div>
            </section>

            <details className="panel advanced-doc">
              <summary>Advanced: storyboard document (JSON)</summary>
              <div className="panel-title" style={{ marginTop: 12 }}>
                <h2>Storyboard document</h2>
                <button className="btn btn-sm" onClick={onSaveDocument} disabled={saving}>
                  {saving ? "Saving…" : "Save document"}
                </button>
              </div>
              <p className="notice" style={{ marginBottom: 10 }}>
                The storyboard JSON is the source of truth. Use the structured editors for day-to-day work and this
                view for advanced changes.
              </p>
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
            </details>
          </div>

          <div>
            <section className="panel">
              <div className="panel-title">
                <h2>Project details</h2>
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
          </div>
        </div>
      )}
    </Shell>
  );
}
