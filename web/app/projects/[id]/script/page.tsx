"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import { Notice } from "@/components/Notice";
import { ProjectNav } from "@/components/ProjectNav";
import { Shell } from "@/components/Shell";
import { api, ApiError } from "@/lib/api";
import { clearDraft, readDraft, useBeforeUnload, writeDraft } from "@/lib/drafts";
import { formatDate } from "@/lib/format";
import type { Project, Script, ScriptStatus } from "@/lib/types";

const WORDS_PER_SECOND = 2.5;

interface ScriptDraft {
  title: string;
  content: string;
  status: ScriptStatus;
}

export default function ScriptPage() {
  const { id } = useParams<{ id: string }>();
  const draftKey = `e2mc:draft:script:${id}`;
  const [project, setProject] = useState<Project | null>(null);
  const [script, setScript] = useState<Script | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [title, setTitle] = useState("");
  const [content, setContent] = useState("");
  const [status, setStatus] = useState<ScriptStatus>("DRAFT");
  const [dirty, setDirty] = useState(false);
  const [saving, setSaving] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useBeforeUnload(dirty);

  const load = useCallback(async () => {
    setLoaded(false);
    setError(null);
    let base: ScriptDraft = { title: "", content: "", status: "DRAFT" };
    try {
      const [p, s] = await Promise.all([api.getProject(id), api.getScript(id)]);
      setProject(p);
      setScript(s);
      base = { title: s.title, content: s.content, status: s.status };
    } catch (err) {
      if (!(err instanceof ApiError && err.status === 404)) {
        setError(err instanceof ApiError ? err.message : "Failed to load script.");
        setLoaded(true);
        return;
      }
      try {
        setProject(await api.getProject(id));
      } catch {
        /* handled below by the error state */
      }
      setScript(null);
    }

    const draft = readDraft<ScriptDraft>(draftKey);
    if (draft) {
      setTitle(draft.title);
      setContent(draft.content);
      setStatus(draft.status);
      setDirty(true);
      setNotice("Recovered unsaved draft from your last session.");
    } else {
      setTitle(base.title);
      setContent(base.content);
      setStatus(base.status);
      setDirty(false);
    }
    setLoaded(true);
  }, [id, draftKey]);

  useEffect(() => {
    void load();
  }, [load]);

  function updateDraft(next: Partial<ScriptDraft>) {
    const draft: ScriptDraft = {
      title: next.title ?? title,
      content: next.content ?? content,
      status: next.status ?? status,
    };
    writeDraft(draftKey, draft);
    setDirty(true);
  }

  async function onSave(event?: React.FormEvent) {
    event?.preventDefault();
    if (saving) return;
    setSaving(true);
    setError(null);
    try {
      const saved = await api.saveScript(id, { title, content, status });
      setScript(saved);
      setDirty(false);
      clearDraft(draftKey);
      setNotice("Script saved.");
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to save script.");
    } finally {
      setSaving(false);
    }
  }

  function onDiscardDraft() {
    clearDraft(draftKey);
    setNotice(null);
    void load();
  }

  const words = content.trim() ? content.trim().split(/\s+/).length : 0;
  const estimated = (words / WORDS_PER_SECOND).toFixed(1);

  return (
    <Shell>
      <div className="breadcrumb">
        <Link href="/">Projects</Link> / <Link href={`/projects/${id}`}>{project?.name ?? "Project"}</Link> /
        Script
      </div>
      <div className="page-head">
        <div>
          <h1>Script</h1>
          <p className="page-sub">
            {words} words · ~{estimated}s narration
            {script ? ` · last saved ${formatDate(script.updated_at)}` : " · not saved yet"}
          </p>
        </div>
        <button className="btn btn-primary" onClick={() => void onSave()} disabled={saving || !dirty}>
          {saving ? "Saving…" : dirty ? "Save script" : "Saved"}
        </button>
      </div>
      <ProjectNav projectId={id} />

      {notice && (
        <Notice
          message={notice}
          onDismiss={() => setNotice(null)}
        />
      )}
      {notice && dirty && (
        <p className="notice" style={{ marginTop: -8, marginBottom: 12 }}>
          <button className="btn btn-sm btn-ghost" onClick={onDiscardDraft}>
            Discard recovered draft
          </button>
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

      {!loaded && !error && <div className="loading">Loading script…</div>}

      {loaded && (
        <form onSubmit={onSave} className="script-layout">
          <div className="script-meta">
            <div className="field">
              <label htmlFor="script-title">Title</label>
              <input
                id="script-title"
                className="input"
                value={title}
                onChange={(e) => {
                  setTitle(e.target.value);
                  updateDraft({ title: e.target.value });
                }}
                placeholder="Untitled script"
                maxLength={200}
              />
            </div>
            <div className="field">
              <label htmlFor="script-status">Status</label>
              <select
                id="script-status"
                className="input"
                value={status}
                onChange={(e) => {
                  const next = e.target.value as ScriptStatus;
                  setStatus(next);
                  updateDraft({ status: next });
                }}
              >
                <option value="DRAFT">Draft</option>
                <option value="IN_REVIEW">In review</option>
                <option value="APPROVED">Approved</option>
              </select>
            </div>
          </div>

          <div className="field">
            <label htmlFor="script-content">Script content</label>
            <textarea
              id="script-content"
              className="textarea script-textarea"
              value={content}
              onChange={(e) => {
                setContent(e.target.value);
                updateDraft({ content: e.target.value });
              }}
              placeholder={"# Opening\nThe moon rises over the ridge…"}
              rows={26}
              spellCheck
            />
          </div>

          <div className="editor-toolbar">
            <span>
              Use <code># Heading</code> lines to define scene sections. Blank lines separate paragraphs.
            </span>
            <span>{dirty ? "Unsaved changes" : "All changes saved"}</span>
          </div>
        </form>
      )}
    </Shell>
  );
}
