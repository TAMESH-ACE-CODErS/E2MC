import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import CreatorStudioPage from "@/app/projects/[id]/create/page";

import { jsonResponse } from "./fixtures";

vi.mock("next/navigation", () => ({
  useParams: () => ({ id: "proj1" }),
  usePathname: () => "/projects/proj1/create",
}));

const completedSource = {
  id: "src1",
  filename: "trip.mp4",
  size_bytes: 2048,
  sha256: "aa".repeat(32),
  status: "COMPLETED",
  phase: "completed",
  duration_seconds: 60,
  width: 320,
  height: 240,
  transcript_status: "ok",
  transcript_segments: 9,
  scene_count: 3,
  error: null,
  created_at: "2026-12-10T10:00:00Z",
  updated_at: "2026-12-10T10:01:00Z",
};

const highlightsDetail = {
  source_id: "src1",
  status: "COMPLETED",
  phase: "completed",
  method: "deterministic",
  detector_version: "highlights-v1",
  note: null,
  error: null,
  candidate_count: 1,
  candidates: [
    {
      id: "h1",
      rank: 1,
      start_seconds: 4,
      end_seconds: 31,
      duration_seconds: 27,
      score: 0.82,
      components: { hook: 0.9 },
      title: "A strong opening moment",
      rationale: "Opens with a hook.",
      evidence: [],
      scenes: [0],
      standalone: true,
    },
  ],
  created_at: "2026-12-10T10:00:00Z",
  updated_at: "2026-12-10T10:01:00Z",
};

const completedClip = {
  id: "clip1",
  candidate_id: "h1",
  candidate_title: "A strong opening moment",
  profile: "original",
  status: "COMPLETED",
  phase: "completed",
  requested_start: 4,
  requested_end: 31,
  requested_duration: 27,
  output_duration: 27.04,
  output_width: 320,
  output_height: 240,
  container: "mov,mp4",
  video_codec: "h264",
  audio_codec: "aac",
  size_bytes: 123456,
  error: null,
  media_path: "/media/proj1/clips/clip1/clip.mp4",
  created_at: "2026-12-10T10:00:00Z",
  updated_at: "2026-12-10T10:01:00Z",
};

const warnQc = {
  clip_job_id: "clip1",
  project_id: "proj1",
  state: "COMPLETED",
  status: "warn",
  qc_version: "qc-v1",
  findings: [
    {
      code: "silence_detected",
      severity: "warn",
      message: "Silence longer than 2.0s detected.",
      start: 10,
      end: 13,
    },
  ],
  measured: {},
  error: null,
  created_at: "2026-12-10T10:02:00Z",
  started_at: "2026-12-10T10:02:00Z",
  finished_at: "2026-12-10T10:02:05Z",
  updated_at: "2026-12-10T10:02:05Z",
};

function reviewFixture(decision: string, reason: string | null = null) {
  return {
    id: "rev1",
    clip_job_id: "clip1",
    project_id: "proj1",
    decision,
    rejection_reason: reason,
    created_at: "2026-12-10T10:03:00Z",
    updated_at: "2026-12-10T10:03:00Z",
    decided_at: "2026-12-10T10:03:00Z",
  };
}

function routedFetch(routes: Array<[string, (init?: RequestInit) => Response]>) {
  const mock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    for (const [fragment, handler] of routes) {
      if (url.includes(fragment)) return handler(init);
    }
    throw new Error(`Unexpected fetch ${init?.method ?? "GET"} ${url}`);
  });
  vi.stubGlobal("fetch", mock);
  return mock;
}

function workflowRoutes(
  overrides: Array<[string, (init?: RequestInit) => Response]> = [],
) {
  return [
    ...overrides,
    ["/review/approve", () => jsonResponse(reviewFixture("APPROVED"))],
    ["/review/reject", (init?: RequestInit) => {
      const body = JSON.parse(String(init?.body ?? "{}")) as { reason?: string };
      return jsonResponse(reviewFixture("REJECTED", body.reason ?? null));
    }],
    ["/qc", () => jsonResponse(warnQc)],
    ["/review", () => jsonResponse({ detail: "Review not found for this clip." }, 404)],
    ["/highlights/clips", () => jsonResponse([completedClip])],
    ["/highlights", () => jsonResponse(highlightsDetail)],
    ["/sources", () => jsonResponse([completedSource])],
    ["/api/ai/status", () => jsonResponse({ enabled: false })],
  ] as Array<[string, (init?: RequestInit) => Response]>;
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("Creator Studio page", () => {
  it("renders the workflow steps and project navigation without a URL import field", async () => {
    routedFetch(workflowRoutes());
    render(<CreatorStudioPage />);

    expect(await screen.findByRole("heading", { name: "Creator Studio" })).toBeInTheDocument();
    for (const step of ["Source footage", "Analysis", "Highlights", "Clips", "Quality & review"]) {
      expect(screen.getByText(step)).toBeInTheDocument();
    }
    expect(screen.getByRole("link", { name: "Creator Studio" })).toHaveAttribute(
      "href",
      "/projects/proj1/create",
    );
    expect(screen.getByRole("link", { name: "Automation" })).toHaveAttribute(
      "href",
      "/projects/proj1/automations",
    );
    // URL ingestion is a later stage: no link/URL input may pretend otherwise.
    expect(screen.queryByLabelText(/video url|paste.*link/i)).not.toBeInTheDocument();
    expect(screen.getByText(/importing from a web link is not available yet/i)).toBeInTheDocument();
  });

  it("uploads a dropped video file through the existing source endpoint", async () => {
    let postedFileName: string | null = null;
    let uploadDone = false;
    routedFetch(
      workflowRoutes([
        [
          "/sources",
          (init?: RequestInit) => {
            if (init?.method === "POST") {
              const form = init.body as FormData;
              const file = form.get("file") as File;
              postedFileName = file.name;
              uploadDone = true;
              return jsonResponse(completedSource);
            }
            return jsonResponse(uploadDone ? [completedSource] : []);
          },
        ],
      ]),
    );
    const { container } = render(<CreatorStudioPage />);
    await screen.findByText("No source videos yet");

    const drop = container.querySelector(".upload-drop");
    expect(drop).not.toBeNull();
    const file = new File(["video-bytes"], "dropped.mp4", { type: "video/mp4" });
    fireEvent.drop(drop as Element, { dataTransfer: { files: [file] } });

    expect(await screen.findByText("trip.mp4")).toBeInTheDocument();
    expect(postedFileName).toBe("dropped.mp4");
  });

  it("labels clips with the Original profile and exposes quality & review", async () => {
    routedFetch(workflowRoutes());
    const user = userEvent.setup();
    render(<CreatorStudioPage />);

    await user.click(await screen.findByRole("button", { name: /trip\.mp4/ }));
    // Candidate title and its generated clip share the same text.
    expect((await screen.findAllByText("A strong opening moment")).length).toBeGreaterThan(0);
    expect((await screen.findAllByText(/Original profile/)).length).toBeGreaterThan(0);
    expect(screen.getByText(/source aspect ratio with the Original profile/)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Quality & review" }));
    expect(await screen.findByText(/Completed with advisories/)).toBeInTheDocument();
    expect(screen.getByText("Advisory")).toBeInTheDocument();
    expect(screen.getByText(/Silence longer than 2\.0s detected/)).toBeInTheDocument();
    expect(screen.getByText(/0:10–0:13/)).toBeInTheDocument();
    expect(screen.getByText("Not reviewed yet")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Approve clip" })).not.toBeDisabled();
  });

  it("approves a clip and reflects the persisted decision", async () => {
    routedFetch(workflowRoutes());
    const user = userEvent.setup();
    render(<CreatorStudioPage />);

    await user.click(await screen.findByRole("button", { name: /trip\.mp4/ }));
    await user.click(await screen.findByRole("button", { name: "Quality & review" }));
    await user.click(await screen.findByRole("button", { name: "Approve clip" }));

    expect(await screen.findByText("Approved")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Approve clip" })).toBeDisabled();
  });

  it("rejects a clip with a persisted reason", async () => {
    routedFetch(workflowRoutes());
    const user = userEvent.setup();
    render(<CreatorStudioPage />);

    await user.click(await screen.findByRole("button", { name: /trip\.mp4/ }));
    await user.click(await screen.findByRole("button", { name: "Quality & review" }));
    await user.type(
      await screen.findByLabelText(/rejection reason/i),
      "Audio cuts out badly",
    );
    await user.click(screen.getByRole("button", { name: "Reject clip" }));

    expect(await screen.findByText("Rejected")).toBeInTheDocument();
    expect(screen.getByText(/Audio cuts out badly/)).toBeInTheDocument();
  });

  it("shows pending quality state and keeps review locked until QC completes", async () => {
    routedFetch(
      workflowRoutes([
        ["/qc", () => jsonResponse({ detail: "QC result not found for this clip." }, 404)],
      ]),
    );
    const user = userEvent.setup();
    render(<CreatorStudioPage />);

    await user.click(await screen.findByRole("button", { name: /trip\.mp4/ }));
    await user.click(await screen.findByRole("button", { name: "Quality & review" }));

    expect(await screen.findByText("Quality check pending…")).toBeInTheDocument();
    expect(screen.getByText(/unlock when the quality check completes/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Approve clip" })).toBeDisabled();
  });
});
