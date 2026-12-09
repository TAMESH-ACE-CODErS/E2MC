import type { Job, Project, ProjectStatus } from "./types";

export const API_BASE = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, {
      ...init,
      headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
      cache: "no-store",
    });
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
  return (await response.json()) as T;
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
  listJobs: (projectId: string) => request<Job[]>(`/api/projects/${projectId}/jobs`),
};

export function mediaUrl(ref: string): string {
  return `${API_BASE}/media/${ref}`;
}
