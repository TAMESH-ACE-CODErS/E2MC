import type {
  AiStatus,
  Asset,
  AutomationProfile,
  AutomationProfileInput,
  ClipJob,
  ClipQc,
  ClipReview,
  EditProfile,
  HighlightDetail,
  Job,
  Preflight,
  Project,
  ProjectStatus,
  SceneAssistResponse,
  SceneImportPreview,
  SceneList,
  Script,
  ScriptAssistResponse,
  SourceSummary,
  StoryboardAssistResponse,
  StoryboardSceneProposal,
} from "./types";

export const API_BASE = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

/** True when a fetch was aborted by the caller (e.g. component unmount). */
export function isAbortError(err: unknown): boolean {
  return (
    typeof err === "object" &&
    err !== null &&
    "name" in err &&
    (err as { name?: unknown }).name === "AbortError"
  );
}

async function send<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, { ...init, cache: "no-store" });
  } catch (err) {
    // Caller-aborted requests (polling cleanup on unmount) are not API
    // failures; surface them as-is so callers can ignore them silently.
    if (isAbortError(err)) throw err;
    throw new ApiError(0, "Cannot reach the E2MC API. Is the backend running on " + API_BASE + "?");
  }
  if (!response.ok) {
    let detail = `Request failed (${response.status}).`;
    try {
      const body = await response.json();
      if (typeof body.detail === "string") detail = body.detail;
      else if (body.detail) detail = JSON.stringify(body.detail);
    } catch {
      /* keep default detail */
    }
    throw new ApiError(response.status, detail);
  }
  return (await response.json()) as T;
}

function request<T>(path: string, init?: RequestInit): Promise<T> {
  return send<T>(path, {
    ...init,
    headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
  });
}

async function sendNoContent(path: string, init?: RequestInit): Promise<void> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, { ...init, cache: "no-store" });
  } catch {
    throw new ApiError(0, "Cannot reach the E2MC API. Is the backend running on " + API_BASE + "?");
  }
  if (!response.ok) {
    let detail = `Request failed (${response.status}).`;
    try {
      const body = await response.json();
      if (typeof body.detail === "string") detail = body.detail;
      else if (body.detail) detail = JSON.stringify(body.detail);
    } catch {
      /* keep default detail */
    }
    throw new ApiError(response.status, detail);
  }
}

function revisionHeaders(revision?: string): Record<string, string> | undefined {
  return revision ? { "X-Storyboard-Revision": revision } : undefined;
}

export const api = {
  listProjects: (status: ProjectStatus | "ALL" = "ACTIVE") =>
    request<Project[]>(`/api/projects?status=${status}`),
  createProject: (name: string, description = "") =>
    request<Project>("/api/projects", { method: "POST", body: JSON.stringify({ name, description }) }),
  getProject: (id: string) => request<Project>(`/api/projects/${id}`),
  updateProject: (id: string, patch: Record<string, unknown>) =>
    request<Project>(`/api/projects/${id}`, { method: "PATCH", body: JSON.stringify(patch) }),
  archiveProject: (id: string) => request<Project>(`/api/projects/${id}`, { method: "DELETE" }),
  submitRender: (id: string) => request<Job>(`/api/projects/${id}/render`, { method: "POST" }),
  getJob: (id: string) => request<Job>(`/api/jobs/${id}`),
  listJobs: (projectId: string, signal?: AbortSignal) =>
    request<Job[]>(`/api/projects/${projectId}/jobs`, { signal }),

  getScript: (projectId: string) => request<Script>(`/api/projects/${projectId}/script`),
  saveScript: (projectId: string, payload: { title: string; content: string; status: string }) =>
    request<Script>(`/api/projects/${projectId}/script`, {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  getAiStatus: (signal?: AbortSignal) => request<AiStatus>("/api/ai/status", { signal }),
  assistScript: (
    projectId: string,
    payload: { mode: "generate" | "rewrite"; brief: string; content?: string },
  ) =>
    request<ScriptAssistResponse>(`/api/projects/${projectId}/script/assist`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  listScenes: (projectId: string) => request<SceneList>(`/api/projects/${projectId}/scenes`),
  addScene: (projectId: string, payload: Record<string, unknown>, revision?: string) =>
    request<SceneList>(`/api/projects/${projectId}/scenes`, {
      method: "POST",
      body: JSON.stringify(payload),
      headers: revisionHeaders(revision),
    }),
  updateScene: (
    projectId: string,
    sceneId: string,
    payload: Record<string, unknown>,
    revision?: string,
  ) =>
    request<SceneList>(`/api/projects/${projectId}/scenes/${sceneId}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
      headers: revisionHeaders(revision),
    }),
  deleteScene: (projectId: string, sceneId: string, revision?: string) =>
    request<SceneList>(`/api/projects/${projectId}/scenes/${sceneId}`, {
      method: "DELETE",
      headers: revisionHeaders(revision),
    }),
  reorderScenes: (projectId: string, order: string[], revision?: string) =>
    request<SceneList>(`/api/projects/${projectId}/scenes/reorder`, {
      method: "POST",
      body: JSON.stringify({ order }),
      headers: revisionHeaders(revision),
    }),
  previewImport: (projectId: string, mode: string) =>
    request<SceneImportPreview>(`/api/projects/${projectId}/scenes/import/preview`, {
      method: "POST",
      body: JSON.stringify({ mode }),
    }),
  assistStoryboard: (projectId: string) =>
    request<StoryboardAssistResponse>(`/api/projects/${projectId}/storyboard/assist`, {
      method: "POST",
    }),
  assistScene: (projectId: string, sceneId: string, instruction?: string) =>
    request<SceneAssistResponse>(`/api/projects/${projectId}/scenes/${sceneId}/assist`, {
      method: "POST",
      body: JSON.stringify({ instruction: instruction?.trim() ? instruction.trim() : undefined }),
    }),
  applyAiStoryboard: (
    projectId: string,
    mode: string,
    scenes: StoryboardSceneProposal[],
    revision?: string,
  ) =>
    request<SceneList>(`/api/projects/${projectId}/scenes/import/ai/apply`, {
      method: "POST",
      body: JSON.stringify({ mode, scenes }),
      headers: revisionHeaders(revision),
    }),
  applyImport: (projectId: string, mode: string, revision?: string) =>
    request<SceneList>(`/api/projects/${projectId}/scenes/import`, {
      method: "POST",
      body: JSON.stringify({ mode }),
      headers: revisionHeaders(revision),
    }),

  uploadAsset: (projectId: string, file: File) => {
    const form = new FormData();
    form.append("file", file);
    return send<Asset>(`/api/projects/${projectId}/assets`, { method: "POST", body: form });
  },
  uploadSource: (projectId: string, file: File) => {
    const form = new FormData();
    form.append("file", file);
    return send<SourceSummary>(`/api/projects/${projectId}/sources`, {
      method: "POST",
      body: form,
    });
  },
  listSources: (projectId: string, signal?: AbortSignal) =>
    request<SourceSummary[]>(`/api/projects/${projectId}/sources`, { signal }),
  cancelSource: (projectId: string, sourceId: string) =>
    request<SourceSummary>(`/api/projects/${projectId}/sources/${sourceId}/cancel`, {
      method: "POST",
    }),
  retrySource: (projectId: string, sourceId: string) =>
    request<SourceSummary>(`/api/projects/${projectId}/sources/${sourceId}/retry`, {
      method: "POST",
    }),
  getHighlights: (projectId: string, sourceId: string, signal?: AbortSignal) =>
    request<HighlightDetail>(`/api/projects/${projectId}/sources/${sourceId}/highlights`, { signal }),
  triggerHighlights: (projectId: string, sourceId: string) =>
    request<HighlightDetail>(`/api/projects/${projectId}/sources/${sourceId}/highlights`, {
      method: "POST",
    }),
  retryHighlights: (projectId: string, sourceId: string) =>
    request<HighlightDetail>(
      `/api/projects/${projectId}/sources/${sourceId}/highlights/retry`,
      { method: "POST" },
    ),
  cancelHighlights: (projectId: string, sourceId: string) =>
    request<HighlightDetail>(
      `/api/projects/${projectId}/sources/${sourceId}/highlights/cancel`,
      { method: "POST" },
    ),
  triggerClips: (projectId: string, sourceId: string, candidateIds: string[]) =>
    request<{ jobs: ClipJob[] }>(
      `/api/projects/${projectId}/sources/${sourceId}/highlights/clips`,
      { method: "POST", body: JSON.stringify({ candidate_ids: candidateIds }) },
    ),
  listClips: (projectId: string, sourceId: string, signal?: AbortSignal) =>
    request<ClipJob[]>(`/api/projects/${projectId}/sources/${sourceId}/highlights/clips`, { signal }),
  getClip: (projectId: string, sourceId: string, clipJobId: string) =>
    request<ClipJob>(
      `/api/projects/${projectId}/sources/${sourceId}/highlights/clips/${clipJobId}`,
    ),
  cancelClip: (projectId: string, sourceId: string, clipJobId: string) =>
    request<ClipJob>(
      `/api/projects/${projectId}/sources/${sourceId}/highlights/clips/${clipJobId}/cancel`,
      { method: "POST" },
    ),
  retryClip: (projectId: string, sourceId: string, clipJobId: string) =>
    request<ClipJob>(
      `/api/projects/${projectId}/sources/${sourceId}/highlights/clips/${clipJobId}/retry`,
      { method: "POST" },
    ),
  // Stage 6.4: persisted advisory QC + editorial review. Both are
  // independent of render status; review requires completed QC (backend
  // enforces with 409, surfaced verbatim to the user).
  getClipQc: (projectId: string, sourceId: string, clipJobId: string, signal?: AbortSignal) =>
    request<ClipQc>(
      `/api/projects/${projectId}/sources/${sourceId}/highlights/clips/${clipJobId}/qc`,
      { signal },
    ),
  getClipReview: (projectId: string, sourceId: string, clipJobId: string, signal?: AbortSignal) =>
    request<ClipReview>(
      `/api/projects/${projectId}/sources/${sourceId}/highlights/clips/${clipJobId}/review`,
      { signal },
    ),
  approveClip: (projectId: string, sourceId: string, clipJobId: string) =>
    request<ClipReview>(
      `/api/projects/${projectId}/sources/${sourceId}/highlights/clips/${clipJobId}/review/approve`,
      { method: "POST", body: JSON.stringify({}) },
    ),
  rejectClip: (projectId: string, sourceId: string, clipJobId: string, reason?: string) =>
    request<ClipReview>(
      `/api/projects/${projectId}/sources/${sourceId}/highlights/clips/${clipJobId}/review/reject`,
      {
        method: "POST",
        body: JSON.stringify(reason?.trim() ? { reason: reason.trim() } : {}),
      },
    ),
  // T2/T3: editing-profile registry (read-only) + automation profiles
  // (saved settings storage; executing a profile does not exist yet).
  listEditProfiles: (signal?: AbortSignal) =>
    request<EditProfile[]>("/api/edit-profiles", { signal }),
  listAutomationProfiles: (projectId: string, signal?: AbortSignal) =>
    request<AutomationProfile[]>(`/api/projects/${projectId}/automation-profiles`, { signal }),
  createAutomationProfile: (projectId: string, payload: AutomationProfileInput) =>
    request<AutomationProfile>(`/api/projects/${projectId}/automation-profiles`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  updateAutomationProfile: (
    projectId: string,
    profileId: string,
    payload: Partial<AutomationProfileInput>,
  ) =>
    request<AutomationProfile>(
      `/api/projects/${projectId}/automation-profiles/${profileId}`,
      { method: "PATCH", body: JSON.stringify(payload) },
    ),
  deleteAutomationProfile: (projectId: string, profileId: string) =>
    sendNoContent(`/api/projects/${projectId}/automation-profiles/${profileId}`, {
      method: "DELETE",
    }),
  listAssets: (projectId: string) => request<Asset[]>(`/api/projects/${projectId}/assets`),
  deleteAsset: (projectId: string, filename: string) =>
    sendNoContent(`/api/projects/${projectId}/assets/${encodeURIComponent(filename)}`, {
      method: "DELETE",
    }),
  getPreflight: (projectId: string) => request<Preflight>(`/api/projects/${projectId}/preflight`),
  updateShortSettings: (
    projectId: string,
    payload: { source_scene_id?: string; duration_seconds?: number },
  ) =>
    request<Project>(`/api/projects/${projectId}/short`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
};

export function mediaUrl(ref: string): string {
  return `${API_BASE}/media/${ref}`;
}

export function assetThumbnailUrl(projectId: string, filename: string): string {
  return `${API_BASE}/api/projects/${projectId}/assets/${encodeURIComponent(filename)}/thumbnail`;
}

export function assetMediaRef(projectId: string, path: string): string | null {
  const match = path.split(/[\\/]assets[\\/]/);
  return match.length === 2 ? `${projectId}/assets/${match[1]}` : null;
}
