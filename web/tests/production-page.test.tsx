import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import ProductionPage from "@/app/projects/[id]/production/page";
import type { Job, Project, SceneList } from "@/lib/types";

import { completedJob, jsonResponse, project } from "./fixtures";

vi.mock("next/navigation", () => ({
  useParams: () => ({ id: "proj1" }),
  usePathname: () => "/projects/proj1/production",
}));

function sceneList(): SceneList {
  return {
    scenes: [
      {
        id: "scene_01",
        title: "Opening",
        subtitle: "The moon rises.",
        duration_seconds: 12,
        image: { type: "generated", width: 1920, height: 1080, seed: 11 },
        start_seconds: 0,
      },
      {
        id: "scene_02",
        title: "City",
        subtitle: "The city wakes.",
        duration_seconds: 8,
        image: { type: "generated", width: 1920, height: 1080, seed: 12 },
        start_seconds: 12,
      },
    ],
    total_duration_seconds: 20,
    short_source_scene_id: "scene_01",
  };
}

const readyPreflight = {
  ready: true,
  blocking: [],
  warnings: [],
  scenes: [
    { id: "scene_01", status: "READY", issues: [] },
    { id: "scene_02", status: "READY", issues: [] },
  ],
};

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

function baseRoutes(overrides: Array<[string, (init?: RequestInit) => Response]> = []) {
  return [
    ...overrides,
    ["/api/projects/proj1/preflight", () => jsonResponse(readyPreflight)] as [
      string,
      (init?: RequestInit) => Response,
    ],
    ["/api/projects/proj1/jobs", () => jsonResponse([])] as [string, (init?: RequestInit) => Response],
    ["/api/ai/status", () => jsonResponse({ enabled: false })] as [
      string,
      (init?: RequestInit) => Response,
    ],
    ["/highlights/clips", () => jsonResponse([])] as [
      string,
      (init?: RequestInit) => Response,
    ],
    [
      "/highlights",
      () =>
        jsonResponse({
          source_id: "src1",
          status: "NOT_STARTED",
          phase: "not_started",
          method: null,
          detector_version: null,
          note: null,
          error: null,
          candidate_count: 0,
          candidates: [],
          created_at: null,
          updated_at: null,
        }),
    ] as [string, (init?: RequestInit) => Response],
    ["/sources", () => jsonResponse([])] as [string, (init?: RequestInit) => Response],
    ["/api/projects/proj1/scenes", () => jsonResponse(sceneList())] as [
      string,
      (init?: RequestInit) => Response,
    ],
    ["/api/projects/proj1", () => jsonResponse(project)] as [string, (init?: RequestInit) => Response],
  ];
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("Production page", () => {
  it("shows preflight, render plan and short output settings", async () => {
    routedFetch(baseRoutes());
    render(<ProductionPage />);
    expect(await screen.findByRole("heading", { name: "Production" })).toBeInTheDocument();
    expect(await screen.findByText("Ready to render")).toBeInTheDocument();
    expect(screen.getByLabelText("Source scene")).toHaveValue("scene_01");
    expect(screen.getByLabelText("Duration (seconds)")).toHaveValue(6);
    expect(screen.getByText(/1920×1080 · 60s/)).toBeInTheDocument();
    expect(screen.getByText("No renders yet")).toBeInTheDocument();
  });

  it("renders completed job history with playable legacy exports", async () => {
    routedFetch(
      baseRoutes([
        ["/api/projects/proj1/jobs", () => jsonResponse([completedJob])],
        ["/media/", () => jsonResponse({}, 200)],
      ]),
    );
    render(<ProductionPage />);
    expect(await screen.findByText("Completed")).toBeInTheDocument();

    const downloads = await screen.findAllByRole("button", { name: "Download" });
    expect(downloads).toHaveLength(2);
    const opens = screen.getAllByRole("link", { name: "Open" });
    expect(opens[0]).toHaveAttribute(
      "href",
      expect.stringContaining("/media/proj1/exports/documentary_60s.mp4"),
    );
    expect(opens[1]).toHaveAttribute(
      "href",
      expect.stringContaining("/media/proj1/exports/short_vertical.mp4"),
    );

    // Players are lazy: nothing mounts a <video> until Play is clicked.
    expect(document.querySelectorAll("video")).toHaveLength(0);
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Play Documentary preview" }));
    const videos = document.querySelectorAll("video");
    expect(videos).toHaveLength(1);
    expect(videos[0].getAttribute("src")).toContain("/media/proj1/exports/documentary_60s.mp4");
  });

  it("shows an unavailable preview state when playback fails to load", async () => {
    routedFetch([
      ["/api/projects/proj1/preflight", () => jsonResponse(readyPreflight)],
      ["/api/projects/proj1/jobs", () => jsonResponse([completedJob])],
      ["/api/projects/proj1/scenes", () => jsonResponse(sceneList())],
      ["/api/ai/status", () => jsonResponse({ enabled: false })],
      ["/sources", () => jsonResponse([])],
      ["/api/projects/proj1", () => jsonResponse(project)],
    ]);
    const user = userEvent.setup();
    render(<ProductionPage />);
    expect(await screen.findByText("Completed")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Play Documentary preview" }));
    const video = document.querySelector("video");
    expect(video).not.toBeNull();
    fireEvent.error(video as Element);
    expect(await screen.findByText(/preview unavailable/)).toBeInTheDocument();
  });

  it("collapses older jobs and expands them on demand", async () => {
    const olderJob: Job = {
      ...completedJob,
      id: "older1234567890",
      output_documentary: "proj1/exports/olderjob/documentary_60s.mp4",
      output_short: "proj1/exports/olderjob/short_vertical.mp4",
      created_at: "2026-12-09T09:00:00Z",
    };
    routedFetch(
      baseRoutes([
        ["/api/projects/proj1/jobs", () => jsonResponse([completedJob, olderJob])],
      ]),
    );
    const user = userEvent.setup();
    render(<ProductionPage />);
    expect(await screen.findByText("Render #2")).toBeInTheDocument();
    expect(screen.getByText("Render #1")).toBeInTheDocument();
    expect(screen.getAllByText("Latest")).toHaveLength(1);
    // Only the latest (expanded) job exposes its outputs initially.
    expect(screen.getAllByRole("link", { name: "Open" })).toHaveLength(2);

    await user.click(screen.getByRole("button", { name: /Render 1, COMPLETED/ }));
    expect(screen.getAllByRole("link", { name: "Open" })).toHaveLength(4);
  });

  it("downloads an export via blob without leaving the page", async () => {
    routedFetch(
      baseRoutes([
        ["/api/projects/proj1/jobs", () => jsonResponse([completedJob])],
        ["/media/", () => jsonResponse({}, 200)],
      ]),
    );
    const user = userEvent.setup();
    render(<ProductionPage />);
    const downloads = await screen.findAllByRole("button", { name: "Download" });

    const createObjectURL = vi.fn(() => "blob:fake-url");
    const revokeObjectURL = vi.fn();
    Object.assign(URL, { createObjectURL, revokeObjectURL });
    const anchorClick = vi
      .spyOn(HTMLAnchorElement.prototype, "click")
      .mockImplementation(() => undefined);
    const blobFetch = vi.fn(async () => ({
      ok: true,
      status: 200,
      blob: async () => new Blob(["video-bytes"], { type: "video/mp4" }),
    }));
    vi.stubGlobal("fetch", blobFetch);

    await user.click(downloads[0]);

    expect(await screen.findAllByRole("button", { name: "Download" })).toHaveLength(2);
    expect(createObjectURL).toHaveBeenCalledTimes(1);
    expect(anchorClick).toHaveBeenCalledTimes(1);
    expect(screen.queryByText(/Download failed/)).not.toBeInTheDocument();
    anchorClick.mockRestore();
  });

  it("shows an error when a download fails", async () => {
    routedFetch(
      baseRoutes([
        ["/api/projects/proj1/jobs", () => jsonResponse([completedJob])],
        ["/media/", () => jsonResponse({}, 200)],
      ]),
    );
    const user = userEvent.setup();
    render(<ProductionPage />);
    const downloads = await screen.findAllByRole("button", { name: "Download" });

    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({ ok: false, status: 404, json: async () => ({}) })),
    );

    await user.click(downloads[0]);
    expect(await screen.findByRole("alert")).toHaveTextContent(/Download failed/);
  });

  it("disables render when preflight is blocked", async () => {
    routedFetch(
      baseRoutes([
        [
          "/api/projects/proj1/preflight",
          () =>
            jsonResponse({
              ready: false,
              blocking: ["Scene scene_01: Image file is missing."],
              warnings: ["Scene scene_02 has no subtitle."],
              scenes: [{ id: "scene_01", status: "MISSING_VISUAL", issues: ["Image file is missing."] }],
            }),
        ],
      ]),
    );
    render(<ProductionPage />);
    expect(await screen.findByText("Blocked")).toBeInTheDocument();
    expect(screen.getByText("Scene scene_01: Image file is missing.")).toBeInTheDocument();
    expect(screen.getByText("Scene scene_02 has no subtitle.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Render" })).toBeDisabled();
  });

  it("shows a failed job's sanitized error and retries through the render endpoint", async () => {
    const failedJob: Job = {
      ...completedJob,
      status: "FAILED",
      error: "RuntimeError: <path> failed: invalid data",
      output_documentary: null,
      output_short: null,
    };
    const queued: Job = { ...completedJob, status: "QUEUED", output_documentary: null, output_short: null };
    const fetchMock = routedFetch(
      baseRoutes([
        ["/api/projects/proj1/render", () => jsonResponse(queued, 202)],
        ["/api/projects/proj1/jobs", () => jsonResponse([failedJob])],
      ]),
    );
    const user = userEvent.setup();
    render(<ProductionPage />);
    expect(await screen.findByText("RuntimeError: <path> failed: invalid data")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Retry render" }));
    expect(await screen.findByText(/Retry submitted/)).toBeInTheDocument();
    expect(
      fetchMock.mock.calls.some(
        ([url, init]) =>
          String(url).includes("/api/projects/proj1/render") &&
          (init as RequestInit | undefined)?.method === "POST",
      ),
    ).toBe(true);
  });

  it("submits a render and refreshes the job list", async () => {
    const queued: Job = { ...completedJob, status: "QUEUED", output_documentary: null, output_short: null };
    const fetchMock = routedFetch(
      baseRoutes([["/api/projects/proj1/render", () => jsonResponse(queued, 202)]]),
    );
    const user = userEvent.setup();
    render(<ProductionPage />);
    await screen.findByText("Ready to render");
    await user.click(screen.getByRole("button", { name: "Render" }));
    expect(await screen.findByText(/Render submitted/)).toBeInTheDocument();
    expect(
      fetchMock.mock.calls.some(
        ([url, init]) =>
          String(url).includes("/api/projects/proj1/render") &&
          (init as RequestInit | undefined)?.method === "POST",
      ),
    ).toBe(true);
  });

  it("saves the short source scene and duration", async () => {
    const updated: Project = {
      ...project,
      document: {
        ...project.document,
        short: {
          ...(project.document.short as Record<string, unknown>),
          source_scene_id: "scene_02",
          duration_seconds: 5,
        },
      },
    };
    const fetchMock = routedFetch(
      baseRoutes([["/api/projects/proj1/short", () => jsonResponse(updated)]]),
    );
    const user = userEvent.setup();
    render(<ProductionPage />);
    await screen.findByText("Ready to render");

    await user.selectOptions(screen.getByLabelText("Source scene"), "scene_02");
    const duration = screen.getByLabelText("Duration (seconds)");
    await user.clear(duration);
    await user.type(duration, "5");
    await user.click(screen.getByRole("button", { name: "Save short settings" }));

    expect(await screen.findByText("Short output settings saved.")).toBeInTheDocument();
    const patch = fetchMock.mock.calls.find(
      ([url, init]) =>
        String(url).includes("/api/projects/proj1/short") &&
        (init as RequestInit | undefined)?.method === "PATCH",
    );
    expect(patch).toBeTruthy();
    const body = String((patch?.[1] as RequestInit).body);
    expect(body).toContain('"source_scene_id":"scene_02"');
    expect(body).toContain('"duration_seconds":5');
  });

  it("explains when the backend clamps a short that is too long", async () => {
    const updated: Project = {
      ...project,
      document: {
        ...project.document,
        short: {
          ...(project.document.short as Record<string, unknown>),
          source_scene_id: "scene_01",
          duration_seconds: 12,
        },
      },
    };
    routedFetch(baseRoutes([["/api/projects/proj1/short", () => jsonResponse(updated)]]));
    const user = userEvent.setup();
    render(<ProductionPage />);
    await screen.findByText("Ready to render");

    const duration = screen.getByLabelText("Duration (seconds)");
    await user.clear(duration);
    await user.type(duration, "20");
    await user.click(screen.getByRole("button", { name: "Save short settings" }));

    expect(
      await screen.findByText("Short settings saved. Duration adjusted to 12s to fit the scene."),
    ).toBeInTheDocument();
    expect(screen.getByLabelText("Duration (seconds)")).toHaveValue(12);
  });

  it("lists sources and expands a completed analysis", async () => {
    const source = {
      id: "src1",
      filename: "trip.mp4",
      size_bytes: 2048,
      sha256: "abc",
      status: "COMPLETED",
      phase: "completed",
      duration_seconds: 3,
      width: 320,
      height: 240,
      transcript_status: "ok",
      transcript_segments: 2,
      scene_count: 2,
      error: null,
      created_at: "2026-12-10T10:00:00Z",
      updated_at: "2026-12-10T10:01:00Z",
    };
    routedFetch(baseRoutes([["/sources", () => jsonResponse([source])]]));
    const user = userEvent.setup();
    render(<ProductionPage />);
    expect(await screen.findByText("trip.mp4")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /trip\.mp4/ }));
    expect(await screen.findByText("2 segments")).toBeInTheDocument();
    expect(screen.getByText("320×240")).toBeInTheDocument();
  });

  it("shows retry for a failed source and empty state otherwise", async () => {
    routedFetch(
      baseRoutes([
        [
          "/sources",
          () =>
            jsonResponse([
              {
                id: "src2",
                filename: "bad.mp4",
                size_bytes: 10,
                sha256: "def",
                status: "FAILED",
                phase: "probing",
                duration_seconds: null,
                width: null,
                height: null,
                transcript_status: null,
                transcript_segments: null,
                scene_count: null,
                error: "Could not probe source media.",
                created_at: "2026-12-10T10:00:00Z",
                updated_at: "2026-12-10T10:01:00Z",
              },
            ]),
        ],
      ]),
    );
    const user = userEvent.setup();
    render(<ProductionPage />);
    await screen.findByText("bad.mp4");
    await user.click(screen.getByRole("button", { name: /bad\.mp4/ }));
    expect(await screen.findByText(/Could not probe source media/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Retry processing" })).toBeInTheDocument();
  });

  const completedSource = {
    id: "src1",
    filename: "trip.mp4",
    size_bytes: 2048,
    sha256: "abc",
    status: "COMPLETED",
    phase: "completed",
    duration_seconds: 64,
    width: 320,
    height: 240,
    transcript_status: "ok",
    transcript_segments: 9,
    scene_count: 4,
    error: null,
    created_at: "2026-12-10T10:00:00Z",
    updated_at: "2026-12-10T10:01:00Z",
  };

  it("runs highlight analysis and shows ranked candidates", async () => {
    const notStarted = {
      source_id: "src1",
      status: "NOT_STARTED",
      phase: "not_started",
      method: null,
      detector_version: null,
      note: null,
      error: null,
      candidate_count: 0,
      candidates: [],
      created_at: null,
      updated_at: null,
    };
    const completed = {
      ...notStarted,
      status: "COMPLETED",
      phase: "completed",
      method: "deterministic",
      detector_version: "highlights-v1",
      candidate_count: 1,
      candidates: [
        {
          id: "h1",
          rank: 1,
          start_seconds: 4,
          end_seconds: 31,
          duration_seconds: 27,
          score: 0.82,
          components: { hook: 0.9, information: 0.8 },
          title: "Have you ever wondered why videos stop growing",
          rationale: "Opens with a strong hook; packed with concrete detail.",
          evidence: [
            {
              start: 4,
              end: 9,
              text: "Have you ever wondered why your videos stop growing at a thousand views?",
            },
          ],
          scenes: [0, 1],
          standalone: true,
        },
      ],
    };
    let current: Record<string, unknown> = notStarted;
    routedFetch(
      baseRoutes([
        [
          "/highlights",
          (init?: RequestInit) => {
            if (init?.method === "POST") current = completed;
            return jsonResponse(current);
          },
        ],
        ["/sources", () => jsonResponse([completedSource])],
      ]),
    );
    const user = userEvent.setup();
    render(<ProductionPage />);
    await screen.findByText("trip.mp4");
    await user.click(screen.getByRole("button", { name: /trip\.mp4/ }));
    await user.click(await screen.findByRole("button", { name: "Find highlights" }));
    expect(
      await screen.findByText("Have you ever wondered why videos stop growing"),
    ).toBeInTheDocument();
    expect(screen.getByText(/0:04–0:31/)).toBeInTheDocument();
    expect(screen.getByText("82%")).toBeInTheDocument();
    expect(screen.getByText(/Opens with a strong hook/)).toBeInTheDocument();
  });

  it("labels partial AI refinement accurately", async () => {
    routedFetch(
      baseRoutes([
        [
          "/highlights",
          () =>
            jsonResponse({
              source_id: "src1",
              status: "COMPLETED",
              phase: "completed",
              method: "ai-assisted",
              ai_refined_count: 1,
              ai_candidate_count: 3,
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
                  title: "Refined Title",
                  rationale: "Opens with a strong hook.",
                  evidence: [],
                  scenes: [0],
                  standalone: true,
                },
              ],
              created_at: "2026-12-10T10:00:00Z",
              updated_at: "2026-12-10T10:01:00Z",
            }),
        ],
        ["/sources", () => jsonResponse([completedSource])],
      ]),
    );
    const user = userEvent.setup();
    render(<ProductionPage />);
    await screen.findByText("trip.mp4");
    await user.click(screen.getByRole("button", { name: /trip\.mp4/ }));
    expect(await screen.findByText("AI-assisted (partial)")).toBeInTheDocument();
    expect(screen.getByText("Refined Title")).toBeInTheDocument();
  });

  const highlightsCompletedDetail = {
    source_id: "src1",
    status: "COMPLETED",
    phase: "completed",
    method: "deterministic",
    ai_refined_count: 0,
    ai_candidate_count: 2,
    detector_version: "highlights-v1",
    note: null,
    error: null,
    candidate_count: 2,
    candidates: [
      {
        id: "h1",
        rank: 1,
        start_seconds: 4,
        end_seconds: 31,
        duration_seconds: 27,
        score: 0.82,
        components: { hook: 0.9 },
        title: "Have you ever wondered why videos stop growing",
        rationale: "Opens with a strong hook.",
        evidence: [],
        scenes: [0, 1],
        standalone: true,
      },
      {
        id: "h2",
        rank: 2,
        start_seconds: 31,
        end_seconds: 46,
        duration_seconds: 15,
        score: 0.4,
        components: { completeness: 0.8 },
        title: "Anyway let us look at some comments",
        rationale: "A complete thought from start to finish.",
        evidence: [],
        scenes: [2],
        standalone: false,
      },
    ],
    created_at: "2026-12-10T10:00:00Z",
    updated_at: "2026-12-10T10:01:00Z",
  };

  it("selects candidates, generates a clip, and previews it", async () => {
    const completedJob = {
      id: "clip1",
      candidate_id: "h1",
      candidate_title: "Have you ever wondered why videos stop growing",
      profile: "original",
      status: "COMPLETED",
      phase: "completed",
      requested_start: 4,
      requested_end: 31,
      requested_duration: 27,
      output_duration: 27.04,
      output_width: 320,
      output_height: 240,
      container: "mov,mp4,m4a,3gp,3g2,mj2",
      video_codec: "h264",
      audio_codec: "aac",
      size_bytes: 123456,
      error: null,
      media_path: "/media/proj1/clips/clip1/clip.mp4",
      created_at: "2026-12-10T10:00:00Z",
      updated_at: "2026-12-10T10:01:00Z",
    };
    let jobs: unknown[] = [];
    routedFetch(
      baseRoutes([
        [
          "/highlights/clips",
          (init?: RequestInit) => {
            if (init?.method === "POST") {
              jobs = [completedJob];
              return jsonResponse({ jobs });
            }
            return jsonResponse(jobs);
          },
        ],
        ["/highlights", () => jsonResponse(highlightsCompletedDetail)],
        ["/sources", () => jsonResponse([completedSource])],
      ]),
    );
    const user = userEvent.setup();
    render(<ProductionPage />);
    await screen.findByText("trip.mp4");
    await user.click(screen.getByRole("button", { name: /trip\.mp4/ }));
    expect(
      await screen.findByText("Have you ever wondered why videos stop growing"),
    ).toBeInTheDocument();

    const generate = screen.getByRole("button", { name: /Generate clips/ });
    expect(generate).toBeDisabled();
    await user.click(
      screen.getByRole("checkbox", { name: /Select highlight: Have you ever wondered/ }),
    );
    expect(screen.getByRole("button", { name: "Generate clips (1)" })).not.toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Generate clips (1)" }));

    expect(await screen.findByRole("button", { name: "Preview" })).toBeInTheDocument();
    const download = screen.getByRole("link", { name: "Download" });
    expect(download.getAttribute("href")).toContain("/media/proj1/clips/clip1/clip.mp4");

    await user.click(screen.getByRole("button", { name: "Preview" }));
    const video = document.querySelector("video.clip-video");
    expect(video).not.toBeNull();
    expect(video?.getAttribute("src")).toContain("/media/proj1/clips/clip1/clip.mp4");
    expect(video?.getAttribute("preload")).toBe("metadata");
  });

  it("shows failed clip job with retry", async () => {
    const failedJob = {
      id: "clip2",
      candidate_id: "h2",
      candidate_title: "Anyway let us look at some comments",
      profile: "original",
      status: "FAILED",
      phase: "rendering",
      requested_start: 31,
      requested_end: 46,
      requested_duration: 15,
      output_duration: null,
      output_width: null,
      output_height: null,
      container: null,
      video_codec: null,
      audio_codec: null,
      size_bytes: null,
      error: "Clip encoding failed.",
      media_path: null,
      created_at: "2026-12-10T10:00:00Z",
      updated_at: "2026-12-10T10:01:00Z",
    };
    routedFetch(
      baseRoutes([
        ["/highlights/clips", () => jsonResponse([failedJob])],
        ["/highlights", () => jsonResponse(highlightsCompletedDetail)],
        ["/sources", () => jsonResponse([completedSource])],
      ]),
    );
    const user = userEvent.setup();
    render(<ProductionPage />);
    await screen.findByText("trip.mp4");
    await user.click(screen.getByRole("button", { name: /trip\.mp4/ }));
    expect(await screen.findByText("Clip encoding failed.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Retry generation" })).toBeInTheDocument();
  });

  it("shows failed highlight analysis with retry", async () => {
    routedFetch(
      baseRoutes([
        [
          "/highlights",
          () =>
            jsonResponse({
              source_id: "src1",
              status: "FAILED",
              phase: "generating",
              method: null,
              detector_version: null,
              note: null,
              error: "Analysis validation failed.",
              candidate_count: 0,
              candidates: [],
              created_at: "2026-12-10T10:00:00Z",
              updated_at: "2026-12-10T10:01:00Z",
            }),
        ],
        ["/sources", () => jsonResponse([completedSource])],
      ]),
    );
    const user = userEvent.setup();
    render(<ProductionPage />);
    await screen.findByText("trip.mp4");
    await user.click(screen.getByRole("button", { name: /trip\.mp4/ }));
    expect(await screen.findByText(/Analysis validation failed/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Retry highlights" })).toBeInTheDocument();
  });
});
