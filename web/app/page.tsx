"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";

import { Notice } from "@/components/Notice";
import { Shell } from "@/components/Shell";
import { StatusChip } from "@/components/StatusChip";
import { api, ApiError } from "@/lib/api";
import { formatDate } from "@/lib/format";
import type { Project, ProjectStatus } from "@/lib/types";

type Filter = ProjectStatus | "ALL";

const FILTERS: Array<{ value: Filter; label: string }> = [
  { value: "ACTIVE", label: "Active" },
  { value: "ARCHIVED", label: "Archived" },
  { value: "ALL", label: "All" },
];

function sceneCount(project: Project): number {
  const scenes = project.document?.scenes;
  return Array.isArray(scenes) ? scenes.length : 0;
}

function documentarySeconds(project: Project): number {
  const documentary = project.document?.documentary as { duration_seconds?: number } | undefined;
  return documentary?.duration_seconds ?? 0;
}

export default function ProjectsPage() {
  const [projects, setProjects] = useState<Project[] | null>(null);
  const [filter, setFilter] = useState<Filter>("ACTIVE");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [creating, setCreating] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);
  const nameInputRef = useRef<HTMLInputElement>(null);

  const load = useCallback(async (activeFilter: Filter) => {
    try {
      setProjects(await api.listProjects(activeFilter));
      setError(null);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to load projects.");
    }
  }, []);

  useEffect(() => {
    setProjects(null);
    void load(filter);
  }, [filter, load]);

  async function onCreate(event: React.FormEvent) {
    event.preventDefault();
    if (!name.trim() || creating) return;
    setCreating(true);
    setError(null);
    try {
      const project = await api.createProject(name.trim());
      setName("");
      setNotice(`Project "${project.name}" created.`);
      await load(filter);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to create project.");
    } finally {
      setCreating(false);
    }
  }

  async function onArchive(project: Project) {
    if (!window.confirm(`Archive project "${project.name}"?`)) return;
    setBusyId(project.id);
    try {
      await api.archiveProject(project.id);
      setNotice(`Project "${project.name}" archived.`);
      await load(filter);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to archive project.");
    } finally {
      setBusyId(null);
    }
  }

  async function onRestore(project: Project) {
    setBusyId(project.id);
    try {
      await api.updateProject(project.id, { status: "ACTIVE" });
      setNotice(`Project "${project.name}" restored.`);
      await load(filter);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to restore project.");
    } finally {
      setBusyId(null);
    }
  }

  const countLabel =
    projects === null ? "" : `${projects.length} ${projects.length === 1 ? "project" : "projects"}`;

  return (
    <Shell>
      <div className="page-head">
        <div>
          <h1>Projects</h1>
          <p className="page-sub">
            Creative productions managed in this workspace{countLabel ? ` · ${countLabel}` : ""}.
          </p>
        </div>
      </div>

      {notice && <Notice message={notice} onDismiss={() => setNotice(null)} />}
      {error && (
        <div className="error-banner" role="alert">
          <span>{error}</span>
          <button className="btn btn-sm btn-ghost" onClick={() => void load(filter)}>
            Retry
          </button>
        </div>
      )}

      <form className="form-row" onSubmit={onCreate} style={{ marginBottom: 20 }}>
        <div className="field">
          <label htmlFor="project-name">New project</label>
          <input
            id="project-name"
            ref={nameInputRef}
            className="input"
            placeholder="e.g. Lunar documentary"
            value={name}
            onChange={(e) => setName(e.target.value)}
            maxLength={200}
            required
          />
        </div>
        <button className="btn btn-primary" type="submit" disabled={!name.trim() || creating}>
          {creating ? "Creating…" : "Create project"}
        </button>
      </form>

      <div className="toolbar" role="group" aria-label="Filter projects">
        {FILTERS.map((f) => (
          <button
            key={f.value}
            className="btn btn-sm btn-filter"
            aria-pressed={filter === f.value}
            onClick={() => setFilter(f.value)}
          >
            {f.label}
          </button>
        ))}
      </div>

      {projects === null && !error && (
        <div className="list" aria-label="Loading projects">
          <div className="skeleton" aria-hidden="true">
            <div className="skeleton-row" />
            <div className="skeleton-row" />
            <div className="skeleton-row" />
          </div>
          <span className="visually-hidden">Loading projects…</span>
        </div>
      )}

      {projects !== null && projects.length === 0 && (
        <div className="list">
          <div className="empty">
            <div className="empty-title">
              {filter === "ACTIVE" ? "No active projects" : filter === "ARCHIVED" ? "No archived projects" : "No projects yet"}
            </div>
            <p>
              {filter === "ARCHIVED"
                ? "Archived projects appear here after you archive them."
                : "Create your first project above. Each project holds a storyboard you can render."}
            </p>
            {filter !== "ARCHIVED" && (
              <p style={{ marginTop: 16 }}>
                <button className="btn btn-sm" onClick={() => nameInputRef.current?.focus()}>
                  Create a project
                </button>
              </p>
            )}
          </div>
        </div>
      )}

      {projects !== null && projects.length > 0 && (
        <div className="list">
          {projects.map((project) => (
            <div className="row" key={project.id}>
              <div className="row-main">
                <Link className="row-title" href={`/projects/${project.id}`}>
                  {project.name}
                </Link>
                {project.description && <div className="row-desc">{project.description}</div>}
                <div className="row-meta">
                  Updated {formatDate(project.updated_at)} · {sceneCount(project)} scenes
                  {documentarySeconds(project) > 0 ? ` · ${documentarySeconds(project)}s documentary` : ""}
                </div>
              </div>
              <StatusChip status={project.status} />
              <div className="row-actions">
                <Link className="btn btn-sm btn-ghost" href={`/projects/${project.id}/create`}>
                  Creator Studio
                </Link>
                <Link className="btn btn-sm" href={`/projects/${project.id}`}>
                  Open
                </Link>
                {project.status === "ARCHIVED" ? (
                  <button
                    className="btn btn-sm btn-ghost"
                    onClick={() => onRestore(project)}
                    disabled={busyId === project.id}
                  >
                    {busyId === project.id ? "Restoring…" : "Restore"}
                  </button>
                ) : (
                  <button
                    className="btn btn-sm btn-ghost btn-danger"
                    onClick={() => onArchive(project)}
                    disabled={busyId === project.id}
                  >
                    {busyId === project.id ? "Archiving…" : "Archive"}
                  </button>
                )}
              </div>
            </div>
          ))}
        </div>
      )}
    </Shell>
  );
}
