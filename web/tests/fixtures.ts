import type { Job, Project } from "@/lib/types";

export const project: Project = {
  id: "proj1",
  name: "Lunar documentary",
  description: "",
  status: "ACTIVE",
  document: {
    schema_version: 1,
    project: "Lunar documentary",
    documentary: {
      output_path: "exports/documentary_60s.mp4",
      width: 1920,
      height: 1080,
      duration_seconds: 60,
    },
    short: {
      output_path: "exports/short_vertical.mp4",
      width: 1080,
      height: 1920,
      duration_seconds: 6,
      source_scene_id: "scene_01",
    },
    audio: { source: "generated", duration_seconds: 60 },
    scenes: [1, 2, 3, 4, 5].map((n) => ({
      id: `scene_0${n}`,
      duration_seconds: 12,
      subtitle: `Scene ${n}`,
    })),
  },
  created_at: "2026-12-09T10:00:00Z",
  updated_at: "2026-12-09T11:00:00Z",
};

export const completedJob: Job = {
  id: "job1234567890",
  project_id: "proj1",
  status: "COMPLETED",
  error: null,
  output_documentary: "proj1/exports/documentary_60s.mp4",
  output_short: "proj1/exports/short_vertical.mp4",
  config: {
    outputs: ["documentary_60s.mp4", "short_vertical.mp4"],
    scene_count: 5,
    total_duration_seconds: 60,
    audio_source: "generated",
    subtitles: true,
  },
  created_at: "2026-12-09T10:05:00Z",
  started_at: "2026-12-09T10:05:01Z",
  finished_at: "2026-12-09T10:06:00Z",
};

export function jsonResponse(body: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
  } as Response;
}
