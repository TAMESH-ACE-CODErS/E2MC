export type ProjectStatus = "ACTIVE" | "ARCHIVED";

export interface Project {
  id: string;
  name: string;
  description: string;
  status: ProjectStatus;
  document: Record<string, unknown>;
  created_at: string;
  updated_at: string;
}

export type JobStatus = "QUEUED" | "RUNNING" | "COMPLETED" | "FAILED" | "CANCELLED";

export interface Job {
  id: string;
  project_id: string;
  status: JobStatus;
  error: string | null;
  output_documentary: string | null;
  output_short: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

export interface StoryboardDocument {
  schema_version: number;
  project: string;
  documentary: { output_path: string; width: number; height: number; duration_seconds: number };
  short: {
    output_path: string;
    width: number;
    height: number;
    duration_seconds: number;
    source_scene_id: string;
  };
  audio: { source: string; duration_seconds: number };
  scenes: Array<{ id: string; duration_seconds: number; subtitle?: string | null }>;
}
