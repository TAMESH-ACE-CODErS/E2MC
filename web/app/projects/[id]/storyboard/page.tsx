"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";

import { AssetPicker } from "@/components/AssetPicker";
import { Notice } from "@/components/Notice";
import { ProjectNav } from "@/components/ProjectNav";
import { Shell } from "@/components/Shell";
import { api, ApiError, assetMediaRef, mediaUrl } from "@/lib/api";
import { clearDraft, readDraft, useBeforeUnload, writeDraft } from "@/lib/drafts";
import { formatDate } from "@/lib/format";
import type {
  Asset,
  Project,
  SceneAssistResponse,
  SceneImportPreview,
  SceneInfo,
  SceneList,
  StoryboardAssistResponse,
  StoryboardSceneProposal,
} from "@/lib/types";

interface SceneDraft {
  title: string;
  subtitle: string;
  duration: string;
  imageType: "generated" | "local";
  seed: string;
  imagePath: string;
  assetId: string;
}

function mutationErrorMessage(err: unknown, fallback: string): string {
  if (err instanceof ApiError && err.status === 409) {
    return "Storyboard changed since you loaded it. Your change was not applied — review the latest scenes, then try again.";
  }
  return err instanceof ApiError ? err.message : fallback;
}

function sceneToDraft(scene: SceneInfo): SceneDraft {
  return {
    title: scene.title ?? "",
    subtitle: scene.subtitle ?? "",
    duration: String(scene.duration_seconds),
    imageType: scene.image?.type === "local" ? "local" : "generated",
    seed: String(scene.image?.seed ?? 1),
    imagePath: scene.image?.path ?? "",
    // The scene list exposes the resolved path, not the asset id.
    assetId: "",
  };
}

export default function StoryboardPage() {
  const { id } = useParams<{ id: string }>();
  const [project, setProject] = useState<Project | null>(null);
  const [data, setData] = useState<SceneList | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [draft, setDraft] = useState<SceneDraft>({
    title: "",
    subtitle: "",
    duration: "6",
    imageType: "generated",
    seed: "1",
    imagePath: "",
    assetId: "",
  });
  const [sceneDirty, setSceneDirty] = useState(false);
  const [aiEnabled, setAiEnabled] = useState<boolean | null>(null);
  const [aiBusy, setAiBusy] = useState(false);
  const [aiPreview, setAiPreview] = useState<StoryboardAssistResponse | null>(null);
  const aiRequestRef = useRef(0);
  const [refineInstruction, setRefineInstruction] = useState("");
  const [refining, setRefining] = useState(false);
  const [refineProposal, setRefineProposal] = useState<
    (SceneAssistResponse & { sceneId: string }) | null
  >(null);
  const refineRequestRef = useRef(0);
  const selectedIdRef = useRef<string | null>(null);
  const [pickerOpen, setPickerOpen] = useState(false);
  const [importMode, setImportMode] = useState<"append" | "replace">("append");
  const [preview, setPreview] = useState<SceneImportPreview | null>(null);

  useBeforeUnload(sceneDirty);

  const sceneDraftKey = useCallback((sceneId: string) => `e2mc:draft:scene:${id}:${sceneId}`, [id]);

  const applyScene = useCallback(
    (scene: SceneInfo) => {
      const base = sceneToDraft(scene);
      const stored = readDraft<SceneDraft>(sceneDraftKey(scene.id));
      if (stored && JSON.stringify(stored) !== JSON.stringify(base)) {
        setDraft(stored);
        setSceneDirty(true);
        setNotice("Recovered unsaved scene draft.");
      } else {
        setDraft(base);
        setSceneDirty(false);
      }
      setSelectedId(scene.id);
    },
    [sceneDraftKey],
  );

  const revisionRef = useRef<string | undefined>(undefined);

  function applySceneList(list: SceneList) {
    revisionRef.current = list.document_revision;
    setData(list);
  }

  const refresh = useCallback(
    async (selectId?: string) => {
      const [next, refreshedProject] = await Promise.all([api.listScenes(id), api.getProject(id)]);
      applySceneList(next);
      setProject(refreshedProject);
      const target = selectId ? next.scenes.find((s) => s.id === selectId) : undefined;
      if (target) applyScene(target);
      else if (!selectedId && next.scenes.length > 0) applyScene(next.scenes[0]);
      else if (selectedId && !next.scenes.some((s) => s.id === selectedId) && next.scenes.length > 0)
        applyScene(next.scenes[0]);
      return next;
    },
    [id, selectedId, applyScene],
  );

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [p, scenes] = await Promise.all([api.getProject(id), api.listScenes(id)]);
      setProject(p);
      applySceneList(scenes);
      if (scenes.scenes.length > 0) applyScene(scenes.scenes[0]);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to load storyboard.");
    } finally {
      setLoading(false);
    }
  }, [id, applyScene]);

  useEffect(() => {
    void load();
  }, [load]);

  const selectedIndex = data?.scenes.findIndex((s) => s.id === selectedId) ?? -1;
  const selected = selectedIndex >= 0 ? data?.scenes[selectedIndex] : undefined;

  function updateDraft(patch: Partial<SceneDraft>) {
    const next = { ...draft, ...patch };
    setDraft(next);
    setSceneDirty(true);
    if (selectedId) writeDraft(sceneDraftKey(selectedId), next);
  }

  async function onSaveScene(event?: React.FormEvent) {
    event?.preventDefault();
    if (!selectedId || busy) return;
    const durationValue = Number(draft.duration);
    if (!Number.isFinite(durationValue) || durationValue <= 0) {
      setError("Duration must be a positive number of seconds.");
      return;
    }
    if (draft.imageType === "local" && !draft.imagePath) {
      setError("Upload an image before saving a local visual.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const payload: Record<string, unknown> = {
        title: draft.title,
        subtitle: draft.subtitle,
        duration_seconds: durationValue,
      };
      if (draft.imageType === "generated") payload.seed = Number(draft.seed) || 1;
      else if (draft.assetId) payload.asset_id = draft.assetId;
      else payload.image_path = draft.imagePath;
      await api.updateScene(id, selectedId, payload, revisionRef.current);
      clearDraft(sceneDraftKey(selectedId));
      setSceneDirty(false);
      setNotice("Scene saved.");
      await refresh(selectedId);
    } catch (err) {
      setError(mutationErrorMessage(err, "Failed to save scene."));
    } finally {
      setBusy(false);
    }
  }

  async function onUploadImage(event: React.ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file || !selectedId) return;
    setBusy(true);
    setError(null);
    try {
      const asset = await api.uploadAsset(id, file);
      updateDraft({ imageType: "local", imagePath: asset.path, assetId: asset.id });
      setNotice(`Uploaded ${asset.original_name}. Save the scene to apply it.`);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to upload image.");
    } finally {
      setBusy(false);
    }
  }

  function onPickAsset(asset: Asset) {
    updateDraft({ imageType: "local", imagePath: asset.path, assetId: asset.id });
    setPickerOpen(false);
    setNotice(`Selected ${asset.original_name}. Save the scene to apply it.`);
  }

  async function onAddScene() {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      const next = await api.addScene(id, { duration_seconds: 6 }, revisionRef.current);
      await refresh(next.scenes[next.scenes.length - 1].id);
      setNotice("Scene added.");
    } catch (err) {
      setError(mutationErrorMessage(err, "Failed to add scene."));
    } finally {
      setBusy(false);
    }
  }

  async function onDeleteScene() {
    if (!selectedId || busy) return;
    if (!window.confirm(`Delete scene ${selectedIndex + 1}? This cannot be undone.`)) return;
    setBusy(true);
    setError(null);
    try {
      await api.deleteScene(id, selectedId, revisionRef.current);
      clearDraft(sceneDraftKey(selectedId));
      setSelectedId(null);
      await refresh();
      setNotice("Scene deleted.");
    } catch (err) {
      setError(mutationErrorMessage(err, "Failed to delete scene."));
    } finally {
      setBusy(false);
    }
  }

  async function onMove(index: number, direction: -1 | 1) {
    if (!data || busy) return;
    const target = index + direction;
    if (target < 0 || target >= data.scenes.length) return;
    const order = data.scenes.map((s) => s.id);
    [order[index], order[target]] = [order[target], order[index]];
    setBusy(true);
    setError(null);
    try {
      applySceneList(await api.reorderScenes(id, order, revisionRef.current));
    } catch (err) {
      setError(mutationErrorMessage(err, "Failed to reorder scenes."));
    } finally {
      setBusy(false);
    }
  }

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

  async function onPreviewImport(mode: "append" | "replace") {
    setImportMode(mode);
    setError(null);
    try {
      setPreview(await api.previewImport(id, mode));
      setAiPreview(null);
    } catch (err) {
      setPreview(null);
      setError(err instanceof ApiError ? err.message : "Failed to preview import.");
    }
  }

  async function onApplyImport() {
    if (busy || !preview) return;
    if (importMode === "replace" && !window.confirm("Replace all scenes with the script sections?")) return;
    setBusy(true);
    setError(null);
    try {
      await api.applyImport(id, importMode, revisionRef.current);
      setPreview(null);
      setSelectedId(null);
      await refresh();
      setNotice(`Imported scenes from script (${importMode}).`);
    } catch (err) {
      setError(mutationErrorMessage(err, "Failed to import scenes."));
    } finally {
      setBusy(false);
    }
  }

  async function onAiDraft() {
    if (aiBusy) return;
    const token = ++aiRequestRef.current;
    setAiBusy(true);
    setError(null);
    try {
      const result = await api.assistStoryboard(id);
      if (aiRequestRef.current !== token) return; // stale response
      setAiPreview(result);
      setPreview(null);
    } catch (err) {
      if (aiRequestRef.current !== token) return;
      setError(err instanceof ApiError ? err.message : "Failed to draft storyboard with AI.");
    } finally {
      if (aiRequestRef.current === token) setAiBusy(false);
    }
  }

  function updateAiScene(index: number, patch: Partial<StoryboardSceneProposal>) {
    setAiPreview((current) => {
      if (!current) return current;
      const scenes = current.scenes.map((scene, i) => (i === index ? { ...scene, ...patch } : scene));
      return {
        ...current,
        scenes,
        total_duration_seconds: Math.round(scenes.reduce((sum, s) => sum + (Number(s.duration_seconds) || 0), 0) * 1000) / 1000,
      };
    });
  }

  useEffect(() => {
    selectedIdRef.current = selectedId;
    refineRequestRef.current++;
    setRefineProposal(null);
    setRefining(false);
  }, [selectedId]);

  useEffect(
    () => () => {
      refineRequestRef.current++;
    },
    [],
  );

  async function onRefineScene() {
    if (refining || !selectedId) return;
    const token = ++refineRequestRef.current;
    const sceneId = selectedId;
    setRefining(true);
    setError(null);
    try {
      const result = await api.assistScene(id, sceneId, refineInstruction);
      if (refineRequestRef.current !== token) return;
      if (selectedIdRef.current !== sceneId) return;
      setRefineProposal({ ...result, sceneId });
    } catch (err) {
      if (refineRequestRef.current !== token) return;
      setError(err instanceof ApiError ? err.message : "Failed to refine scene with AI.");
    } finally {
      if (refineRequestRef.current === token) setRefining(false);
    }
  }

  function onUseRefineProposal() {
    if (!refineProposal || refineProposal.sceneId !== selectedId) return;
    updateDraft({
      title: refineProposal.title,
      subtitle: refineProposal.subtitle,
      duration: String(refineProposal.duration_seconds),
    });
    setRefineProposal(null);
    setNotice("Refinement loaded into the editor. Review it, then save the scene.");
  }

  async function onApplyAiStoryboard() {
    if (busy || aiBusy || !aiPreview) return;
    if (importMode === "replace" && !window.confirm("Replace all scenes with the AI draft?")) return;
    setBusy(true);
    setError(null);
    try {
      await api.applyAiStoryboard(id, importMode, aiPreview.scenes, revisionRef.current);
      setAiPreview(null);
      setSelectedId(null);
      await refresh();
      setNotice(`AI storyboard applied (${importMode}).`);
    } catch (err) {
      setError(mutationErrorMessage(err, "Failed to apply AI storyboard."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Shell>
      <div className="breadcrumb">
        <Link href="/">Projects</Link> / <Link href={`/projects/${id}`}>{project?.name ?? "Project"}</Link> /
        Storyboard
      </div>
      <div className="page-head">
        <div>
          <h1>Storyboard</h1>
          <p className="page-sub">
            {data ? `${data.scenes.length} scenes · ${data.total_duration_seconds}s total` : "Scene plan"}
            {data ? ` · short source: ${data.short_source_scene_id}` : ""}
            {project ? ` · updated ${formatDate(project.updated_at)}` : ""}
          </p>
        </div>
        <div className="row-actions">
          <select
            className="input"
            style={{ width: 130 }}
            value={importMode}
            onChange={(e) => setImportMode(e.target.value as "append" | "replace")}
            aria-label="Import mode"
          >
            <option value="append">Append</option>
            <option value="replace">Replace</option>
          </select>
          <button className="btn" onClick={() => void onPreviewImport(importMode)} disabled={busy}>
            Import from script
          </button>
          <button
            className="btn"
            onClick={() => void onAiDraft()}
            disabled={busy || aiBusy || aiEnabled !== true}
            title={aiEnabled === false ? "AI assistance is not configured on this server" : undefined}
          >
            {aiBusy ? "Drafting…" : "Draft with AI"}
          </button>
        </div>
      </div>
      {aiEnabled === true && (
        <p className="notice" style={{ marginTop: -12, marginBottom: 16 }}>
          Sends your script text to the configured AI provider.
        </p>
      )}
      {aiEnabled === false && (
        <p className="notice" style={{ marginTop: -12, marginBottom: 16 }}>
          AI assistance is not configured on this server.
        </p>
      )}
      <ProjectNav projectId={id} />

      {notice && <Notice message={notice} onDismiss={() => setNotice(null)} />}
      {error && (
        <div className="error-banner" role="alert">
          <span>{error}</span>
          <button className="btn btn-sm btn-ghost" onClick={() => void load()}>
            Retry
          </button>
        </div>
      )}

      {loading && !data && <div className="loading">Loading storyboard…</div>}

      {data && (
        <div className="studio">
          <aside className="panel scene-list" aria-label="Scene list">
            <div className="panel-title">
              <h2>Scenes</h2>
              <button className="btn btn-sm" onClick={onAddScene} disabled={busy}>
                + Add
              </button>
            </div>
            <ol>
              {data.scenes.map((scene, index) => (
                <li key={scene.id} className={scene.id === selectedId ? "scene-item selected" : "scene-item"}>
                  <button className="scene-select" onClick={() => applyScene(scene)}>
                    <span className="scene-number">{index + 1}</span>
                    <span className="scene-label">
                      <span className="scene-name">{scene.title || `Scene ${index + 1}`}</span>
                      <span className="scene-sub">{scene.subtitle || "No subtitle"}</span>
                    </span>
                    <span className="scene-duration">{scene.duration_seconds}s</span>
                  </button>
                  <div className="scene-move">
                    <button
                      className="btn btn-sm btn-ghost"
                      aria-label={`Move scene ${index + 1} up`}
                      disabled={index === 0 || busy}
                      onClick={() => void onMove(index, -1)}
                    >
                      ↑
                    </button>
                    <button
                      className="btn btn-sm btn-ghost"
                      aria-label={`Move scene ${index + 1} down`}
                      disabled={index === data.scenes.length - 1 || busy}
                      onClick={() => void onMove(index, 1)}
                    >
                      ↓
                    </button>
                  </div>
                </li>
              ))}
            </ol>
          </aside>

          <section className="panel scene-editor">
            {selected ? (
              <form onSubmit={onSaveScene}>
                <div className="panel-title">
                  <h2>Scene {selectedIndex + 1}</h2>
                  <div className="row-actions">
                    <button type="button" className="btn btn-sm btn-danger" onClick={onDeleteScene} disabled={busy}>
                      Delete
                    </button>
                    <button type="submit" className="btn btn-sm btn-primary" disabled={busy || !sceneDirty}>
                      {busy ? "Saving…" : sceneDirty ? "Save scene" : "Saved"}
                    </button>
                  </div>
                </div>

                <div className="form-grid">
                  <div className="field">
                    <label htmlFor="scene-title">Title</label>
                    <input
                      id="scene-title"
                      className="input"
                      value={draft.title}
                      onChange={(e) => updateDraft({ title: e.target.value })}
                      placeholder="Opening"
                      maxLength={200}
                    />
                  </div>
                  <div className="field">
                    <label htmlFor="scene-duration">Duration (seconds)</label>
                    <input
                      id="scene-duration"
                      className="input"
                      type="number"
                      min="0.5"
                      step="0.5"
                      value={draft.duration}
                      onChange={(e) => updateDraft({ duration: e.target.value })}
                    />
                  </div>
                </div>

                <div className="field">
                  <label htmlFor="scene-subtitle">Subtitle / narration</label>
                  <textarea
                    id="scene-subtitle"
                    className="textarea"
                    rows={3}
                    value={draft.subtitle}
                    onChange={(e) => updateDraft({ subtitle: e.target.value })}
                    placeholder="Text burned into the video"
                  />
                </div>

                <div className="form-grid">
                  <div className="field">
                    <label htmlFor="scene-image-type">Image source</label>
                    <select
                      id="scene-image-type"
                      className="input"
                      value={draft.imageType}
                      onChange={(e) => updateDraft({ imageType: e.target.value as "generated" | "local" })}
                    >
                      <option value="generated">Generated</option>
                      <option value="local">Local file</option>
                    </select>
                  </div>
                  {draft.imageType === "generated" ? (
                    <div className="field">
                      <label htmlFor="scene-seed">Visual seed</label>
                      <input
                        id="scene-seed"
                        className="input"
                        type="number"
                        value={draft.seed}
                        onChange={(e) => updateDraft({ seed: e.target.value })}
                      />
                    </div>
                  ) : (
                    <div className="field">
                      <label htmlFor="scene-image-upload">Local image</label>
                      {assetMediaRef(id, draft.imagePath) ? (
                        <div className="asset-preview">
                          {/* eslint-disable-next-line @next/next/no-img-element */}
                          <img src={mediaUrl(assetMediaRef(id, draft.imagePath) as string)} alt="Assigned scene visual" />
                        </div>
                      ) : (
                        <div className="asset-preview asset-preview-empty">No image selected</div>
                      )}
                      <div className="row-actions" style={{ marginBottom: 8 }}>
                        <button
                          type="button"
                          className="btn btn-sm"
                          onClick={() => setPickerOpen((open) => !open)}
                          aria-expanded={pickerOpen}
                        >
                          {pickerOpen ? "Hide library" : "Choose from library"}
                        </button>
                      </div>
                      <input
                        id="scene-image-upload"
                        className="input"
                        type="file"
                        accept="image/png,image/jpeg,image/webp"
                        onChange={onUploadImage}
                        disabled={busy}
                      />
                      {draft.imagePath && (
                        <button
                          type="button"
                          className="btn btn-sm btn-ghost btn-danger"
                          onClick={() => updateDraft({ imagePath: "", assetId: "" })}
                        >
                          Remove image (use generated visual)
                        </button>
                      )}
                    </div>
                  )}
                </div>

                {pickerOpen && draft.imageType === "local" && (
                  <AssetPicker
                    projectId={id}
                    selectedFilename={assetMediaRef(id, draft.imagePath)?.split("/").pop()}
                    onSelect={onPickAsset}
                    onClose={() => setPickerOpen(false)}
                  />
                )}

                <div className="ai-scene-panel">
                  <h3>Refine scene with AI</h3>
                  {aiEnabled === true && (
                    <p className="notice" style={{ marginBottom: 10 }}>
                      Sends this scene and its neighbours to the configured AI provider.
                    </p>
                  )}
                  {aiEnabled === false && (
                    <p className="notice" style={{ marginBottom: 10 }}>
                      AI assistance is not configured on this server.
                    </p>
                  )}
                  <div className="field">
                    <label htmlFor="scene-refine-instruction">Refinement instruction (optional)</label>
                    <input
                      id="scene-refine-instruction"
                      className="input"
                      value={refineInstruction}
                      maxLength={2000}
                      onChange={(e) => setRefineInstruction(e.target.value)}
                      placeholder="e.g. Make the narration more engaging"
                    />
                  </div>
                  <div style={{ marginTop: 10 }}>
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => void onRefineScene()}
                      disabled={refining || !selectedId || aiEnabled !== true}
                    >
                      {refining ? "Refining…" : "Refine with AI"}
                    </button>
                  </div>
                  {refineProposal && (
                    <div className="ai-scene-proposal">
                      <div className="field" style={{ marginBottom: 10 }}>
                        <label htmlFor="scene-proposal-title">Proposed title</label>
                        <input
                          id="scene-proposal-title"
                          className="input"
                          value={refineProposal.title}
                          maxLength={200}
                          onChange={(e) =>
                            setRefineProposal({ ...refineProposal, title: e.target.value })
                          }
                        />
                      </div>
                      <div className="field" style={{ marginBottom: 10 }}>
                        <label htmlFor="scene-proposal-subtitle">Proposed narration</label>
                        <textarea
                          id="scene-proposal-subtitle"
                          className="textarea"
                          rows={3}
                          value={refineProposal.subtitle}
                          maxLength={5000}
                          onChange={(e) =>
                            setRefineProposal({ ...refineProposal, subtitle: e.target.value })
                          }
                        />
                      </div>
                      <div className="field" style={{ marginBottom: 12 }}>
                        <label htmlFor="scene-proposal-duration">Proposed duration (seconds)</label>
                        <input
                          id="scene-proposal-duration"
                          className="input"
                          type="number"
                          min="0.5"
                          step="0.5"
                          value={refineProposal.duration_seconds}
                          onChange={(e) =>
                            setRefineProposal({
                              ...refineProposal,
                              duration_seconds: Number(e.target.value),
                            })
                          }
                        />
                      </div>
                      <div className="ai-actions">
                        <button type="button" className="btn btn-primary btn-sm" onClick={onUseRefineProposal}>
                          Use in editor
                        </button>
                        <button
                          type="button"
                          className="btn btn-sm btn-ghost"
                          onClick={() => setRefineProposal(null)}
                        >
                          Discard
                        </button>
                      </div>
                    </div>
                  )}
                </div>

                <p className="notice" style={{ marginTop: 12 }}>
                  Starts at {selected.start_seconds}s. The documentary and short durations update automatically.
                </p>
              </form>
            ) : (
              <div className="empty">
                <div className="empty-title">No scene selected</div>
                <p>Select a scene from the list or add a new one.</p>
              </div>
            )}
          </section>
        </div>
      )}

      {preview && (
        <section className="panel" style={{ marginTop: 16 }}>
          <div className="panel-title">
            <h2>Import preview ({preview.mode})</h2>
            <button className="btn btn-sm btn-ghost" onClick={() => setPreview(null)}>
              Cancel
            </button>
          </div>
          <p className="notice" style={{ marginBottom: 10 }}>
            {preview.scenes.length} scenes · {preview.total_duration_seconds}s total. Nothing is applied until you
            confirm.
          </p>
          <div className="list">
            {preview.scenes.map((scene, index) => (
              <div className="row" key={scene.id + index}>
                <div className="row-main">
                  <div className="row-title">
                    {index + 1}. {scene.title || scene.id}
                  </div>
                  <div className="row-meta">{scene.subtitle || "No subtitle"}</div>
                </div>
                <span className="scene-duration">{scene.duration_seconds}s</span>
              </div>
            ))}
          </div>
          <div style={{ marginTop: 12 }}>
            <button className="btn btn-primary" onClick={() => void onApplyImport()} disabled={busy}>
              {busy ? "Applying…" : `Apply ${preview.mode} import`}
            </button>
          </div>
        </section>
      )}

      {aiPreview && (
        <section className="panel" style={{ marginTop: 16 }} aria-label="AI storyboard preview">
          <div className="panel-title">
            <h2>AI storyboard preview ({importMode})</h2>
            <button className="btn btn-sm btn-ghost" onClick={() => setAiPreview(null)}>
              Discard
            </button>
          </div>
          <p className="notice" style={{ marginBottom: 10 }}>
            {aiPreview.scenes.length} scenes · {aiPreview.total_duration_seconds}s total · model{" "}
            {aiPreview.model}. Review and edit freely — nothing is applied until you confirm.
          </p>
          <div className="list">
            {aiPreview.scenes.map((scene, index) => (
              <div className="row" key={index}>
                <div className="row-main">
                  <input
                    className="input"
                    style={{ marginBottom: 6 }}
                    value={scene.title}
                    maxLength={200}
                    onChange={(e) => updateAiScene(index, { title: e.target.value })}
                    aria-label={`Title for proposed scene ${index + 1}`}
                  />
                  <input
                    className="input"
                    value={scene.subtitle}
                    maxLength={5000}
                    onChange={(e) => updateAiScene(index, { subtitle: e.target.value })}
                    aria-label={`Subtitle for proposed scene ${index + 1}`}
                  />
                </div>
                <input
                  className="input"
                  style={{ width: 90 }}
                  type="number"
                  min="0.5"
                  step="0.5"
                  value={scene.duration_seconds}
                  onChange={(e) => updateAiScene(index, { duration_seconds: Number(e.target.value) })}
                  aria-label={`Duration for proposed scene ${index + 1}`}
                />
              </div>
            ))}
          </div>
          <div style={{ marginTop: 12 }}>
            <button className="btn btn-primary" onClick={() => void onApplyAiStoryboard()} disabled={busy || aiBusy}>
              {busy ? "Applying…" : `Apply ${importMode} AI draft`}
            </button>
          </div>
        </section>
      )}
    </Shell>
  );
}
