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
import type { Project, Script, ScriptAssistResponse, ScriptStatus } from "@/lib/types";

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
  const [aiEnabled, setAiEnabled] = useState<boolean | null>(null);
  const [assistMode, setAssistMode] = useState<"generate" | "rewrite">("generate");
  const [assistBrief, setAssistBrief] = useState("");
  const [assisting, setAssisting] = useState(false);
  const [proposal, setProposal] = useState<ScriptAssistResponse | null>(null);
  const [assistError, setAssistError] = useState<string | null>(null);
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

  useEffect(() => {
    let cancelled = false;
    api
      .getAiStatus()
      .then((status) => {
        if (!cancelled) setAiEnabled(status.enabled);
      })
      .catch(() => {
        if (!cancelled) setAiEnabled(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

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

  async function onAssist() {
    if (assisting || !assistBrief.trim()) return;
    if (assistMode === "rewrite" && !content.trim()) {
      setAssistError("Write or paste script text first, then rewrite it.");
      return;
    }
    setAssisting(true);
    setAssistError(null);
    try {
      const result = await api.assistScript(id, {
        mode: assistMode,
        brief: assistBrief.trim(),
        content: assistMode === "rewrite" ? content : undefined,
      });
      setProposal(result);
    } catch (err) {
      setAssistError(err instanceof ApiError ? err.message : "AI assistance failed. Your script is unchanged.");
    } finally {
      setAssisting(false);
    }
  }

  function onUseProposal() {
    if (!proposal) return;
    if (dirty || content.trim() || title.trim()) {
      const confirmed = window.confirm(
        "Replace the current editor content with the AI draft? Unsaved text will be replaced in the editor; nothing is saved until you click Save script.",
      );
      if (!confirmed) return;
    }
    setTitle(proposal.title);
    setContent(proposal.content);
    updateDraft({ title: proposal.title, content: proposal.content, status });
    setProposal(null);
    setAssistError(null);
    setNotice("AI draft loaded into the editor. Review it, then save.");
  }

  function onDiscardProposal() {
    setProposal(null);
    setAssistError(null);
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
        <>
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

        <section className="panel ai-panel" aria-label="AI script assistant">
          <div className="panel-title">
            <h2>AI draft assistant</h2>
          </div>
          {aiEnabled === null && <p className="notice">Checking AI availability…</p>}
          {aiEnabled === false && (
            <p className="notice">AI assistance is not configured on this server.</p>
          )}
          {aiEnabled === true && (
            <>
              <p className="notice">
                Sends your brief and script text to the configured AI provider.
              </p>
              <div className="field" style={{ marginTop: 12 }}>
                <label htmlFor="ai-mode">Mode</label>
                <select
                  id="ai-mode"
                  className="input"
                  value={assistMode}
                  onChange={(e) => setAssistMode(e.target.value as "generate" | "rewrite")}
                >
                  <option value="generate">Draft from brief</option>
                  <option value="rewrite">Rewrite current script</option>
                </select>
              </div>
              <div className="field" style={{ marginTop: 12 }}>
                <label htmlFor="ai-brief">
                  {assistMode === "rewrite" ? "Rewrite instruction" : "Brief"}
                </label>
                <textarea
                  id="ai-brief"
                  className="textarea"
                  rows={3}
                  maxLength={2000}
                  value={assistBrief}
                  onChange={(e) => setAssistBrief(e.target.value)}
                  placeholder={
                    assistMode === "rewrite"
                      ? "e.g. Make it punchier and add a closing line"
                      : "e.g. A 60-second narration about the first moon landing, two scenes"
                  }
                />
              </div>
              {assistError && (
                <div className="error-banner" role="alert" style={{ marginTop: 12, marginBottom: 0 }}>
                  <span>{assistError}</span>
                </div>
              )}
              <div style={{ marginTop: 12 }}>
                <button
                  type="button"
                  className="btn"
                  onClick={() => void onAssist()}
                  disabled={
                    assisting ||
                    !assistBrief.trim() ||
                    (assistMode === "rewrite" && !content.trim())
                  }
                >
                  {assisting ? "Drafting…" : "Draft with AI"}
                </button>
              </div>
              {proposal && (
                <div className="ai-proposal">
                  <div className="ai-proposal-title">{proposal.title}</div>
                  <p className="notice">
                    Proposal · {proposal.content.trim().split(/\s+/).filter(Boolean).length} words · ~
                    {(
                      proposal.content.trim().split(/\s+/).filter(Boolean).length / WORDS_PER_SECOND
                    ).toFixed(1)}
                    s narration · model {proposal.model}
                  </p>
                  <div className="ai-preview">{proposal.content}</div>
                  <div className="ai-actions">
                    <button type="button" className="btn btn-primary btn-sm" onClick={onUseProposal}>
                      Use as draft
                    </button>
                    <button type="button" className="btn btn-sm btn-ghost" onClick={onDiscardProposal}>
                      Discard
                    </button>
                  </div>
                </div>
              )}
            </>
          )}
        </section>
        </>
      )}
    </Shell>
  );
}
