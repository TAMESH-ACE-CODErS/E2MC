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

export interface JobConfig {
  outputs: string[];
  scene_count: number;
  total_duration_seconds: number;
  audio_source: string;
  subtitles: boolean;
}

export interface Job {
  id: string;
  project_id: string;
  status: JobStatus;
  error: string | null;
  output_documentary: string | null;
  output_short: string | null;
  config: JobConfig | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

export interface Asset {
  id: string;
  filename: string;
  original_name: string;
  format: string;
  width: number;
  height: number;
  path: string;
  media_ref: string;
  size_bytes: number;
  created_at: string;
  used_by_scene_ids: string[];
  missing: boolean;
}

export interface PreflightScene {
  id: string;
  status: "READY" | "MISSING_VISUAL" | "INVALID_CONFIGURATION";
  issues: string[];
}

export interface Preflight {
  ready: boolean;
  blocking: string[];
  warnings: string[];
  scenes: PreflightScene[];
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

export type ScriptStatus = "DRAFT" | "IN_REVIEW" | "APPROVED";

export interface Script {
  id: string;
  project_id: string;
  title: string;
  content: string;
  status: ScriptStatus;
  word_count: number;
  estimated_duration_seconds: number;
  created_at: string;
  updated_at: string;
}

export interface AiStatus {
  enabled: boolean;
}

export interface ScriptAssistResponse {
  title: string;
  content: string;
  model: string;
}

export interface StoryboardAssistResponse {
  scenes: StoryboardSceneProposal[];
  total_duration_seconds: number;
  model: string;
}

export interface StoryboardSceneProposal {
  title: string;
  subtitle: string;
  duration_seconds: number;
  seed: number;
}

export interface SceneInfo {
  id: string;
  title: string | null;
  subtitle: string | null;
  duration_seconds: number;
  image: { type?: string; width?: number; height?: number; seed?: number; path?: string };
  start_seconds: number;
}

export interface SceneAssistResponse {
  title: string;
  subtitle: string;
  duration_seconds: number;
  model: string;
}

export interface SourceSummary {
  id: string;
  filename: string;
  size_bytes: number;
  sha256: string;
  status: string;
  phase: string;
  duration_seconds: number | null;
  width: number | null;
  height: number | null;
  transcript_status: string | null;
  transcript_segments: number | null;
  scene_count: number | null;
  error: string | null;
  // T2 provenance (additive, optional for older fixtures/payloads).
  origin_type?: string;
  provider?: string | null;
  provider_id?: string | null;
  submitted_url?: string | null;
  resolved_url?: string | null;
  rights_basis?: string | null;
  rights_confirmed_at?: string | null;
  provider_metadata?: Record<string, unknown>;
  created_at: string;
  updated_at: string;
}

export interface HighlightEvidence {
  start: number;
  end: number;
  text: string;
}

export interface HighlightCandidate {
  id: string;
  rank: number;
  start_seconds: number;
  end_seconds: number;
  duration_seconds: number;
  score: number;
  components: Record<string, number>;
  title: string;
  rationale: string;
  evidence: HighlightEvidence[];
  scenes: number[];
  standalone: boolean;
}

export interface HighlightDetail {
  source_id: string;
  status: string;
  phase: string;
  method: string | null;
  ai_refined_count: number | null;
  ai_candidate_count: number | null;
  detector_version: string | null;
  note: string | null;
  error: string | null;
  candidate_count: number;
  candidates: HighlightCandidate[];
  created_at: string | null;
  updated_at: string | null;
}

export interface ClipJob {
  id: string;
  candidate_id: string;
  candidate_title: string;
  profile: string;
  status: string;
  phase: string;
  requested_start: number;
  requested_end: number;
  requested_duration: number;
  output_duration: number | null;
  output_width: number | null;
  output_height: number | null;
  container: string | null;
  video_codec: string | null;
  audio_codec: string | null;
  size_bytes: number | null;
  error: string | null;
  media_path: string | null;
  created_at: string;
  updated_at: string;
}

export interface SceneList {
  scenes: SceneInfo[];
  total_duration_seconds: number;
  short_source_scene_id: string;
  document_revision?: string;
}

export interface SceneImportPreview {
  mode: string;
  scenes: SceneInfo[];
  total_duration_seconds: number;
}

// Stage 6.4 QC + editorial review (persisted; QC state is independent of
// clip render status and review is independent of QC findings).
export interface ClipQcFinding {
  code: string;
  severity: string;
  message: string;
  start: number | null;
  end: number | null;
}

export interface ClipQc {
  clip_job_id: string;
  project_id: string;
  state: string; // QUEUED | RUNNING | COMPLETED | FAILED (execution lifecycle)
  status: string | null; // verdict once executed: pass | warn | incomplete
  qc_version: string | null;
  findings: ClipQcFinding[];
  measured: Record<string, unknown>;
  error: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  updated_at: string;
}

export type ClipReviewDecision = "PENDING" | "APPROVED" | "REJECTED";

export interface ClipReview {
  id: string;
  clip_job_id: string;
  project_id: string;
  decision: ClipReviewDecision;
  rejection_reason: string | null;
  created_at: string;
  updated_at: string;
  decided_at: string | null;
}

// T2 editing-profile registry entry. `rendering_implemented` is the
// honest capability signal; only `original` is true today.
export interface EditProfile {
  id: string;
  version: number;
  display_name: string;
  category: string;
  output_kind: string | null;
  aspect_ratio: string | null;
  target_width: number | null;
  target_height: number | null;
  resolution_policy: string;
  crop_strategy: string;
  caption_support: string;
  audio_processing: string;
  rendering_implemented: boolean;
  available: boolean;
  description: string;
}

// T2 automation profile: saved configuration only (executes nothing).
export interface AutomationProfile {
  id: string;
  project_id: string;
  name: string;
  description: string;
  enabled: boolean;
  outputs: string[];
  output_counts: Record<string, number>;
  min_duration_seconds: number | null;
  max_duration_seconds: number | null;
  theme: string;
  audience: string;
  language: string;
  edit_profile_ids: string[];
  schema_version: number;
  created_at: string;
  updated_at: string;
}

export interface AutomationProfileInput {
  name: string;
  description: string;
  enabled: boolean;
  outputs: string[];
  output_counts: Record<string, number>;
  min_duration_seconds: number | null;
  max_duration_seconds: number | null;
  theme: string;
  audience: string;
  language: string;
  edit_profile_ids: string[];
}
