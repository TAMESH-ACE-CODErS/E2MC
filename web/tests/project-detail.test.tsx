import { render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import ProjectPage from "@/app/projects/[id]/page";
import type { Job } from "@/lib/types";

import { completedJob, jsonResponse, project } from "./fixtures";

vi.mock("next/navigation", () => ({
  useParams: () => ({ id: "proj1" }),
  usePathname: () => "/projects/proj1",
}));

type Route = [fragment: string, handler: () => Response];

function routedFetch(routes: Route[]) {
  const mock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    for (const [fragment, handler] of routes) {
      if (url.includes(fragment)) return handler();
    }
    throw new Error("Unexpected fetch: " + url);
  });
  vi.stubGlobal("fetch", mock);
  return mock;
}

const jobsFirst: Route[] = [
  ["/api/projects/proj1/preflight", () => jsonResponse({ ready: true, blocking: [], warnings: [], scenes: [] })],
    ["/api/projects/proj1/jobs", () => jsonResponse([])],
  ["/api/projects/proj1", () => jsonResponse(project)],
];

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("Project details page", () => {
  it("renders project details and the storyboard", async () => {
    routedFetch(jobsFirst);
    render(<ProjectPage />);
    expect(await screen.findByRole("heading", { name: "Lunar documentary" })).toBeInTheDocument();
    expect(screen.getByLabelText("Storyboard JSON")).toBeInTheDocument();
    expect(screen.getByText(/5 scenes · 60s documentary/)).toBeInTheDocument();
  });

  it("shows a not-found state for invalid project ids", async () => {
    routedFetch([
      ["/api/projects/proj1/preflight", () => jsonResponse({ ready: true, blocking: [], warnings: [], scenes: [] })],
    ["/api/projects/proj1/jobs", () => jsonResponse({ detail: "Project not found." }, 404)],
      ["/api/projects/proj1", () => jsonResponse({ detail: "Project not found." }, 404)],
    ]);
    render(<ProjectPage />);
    expect(await screen.findByText("Project not found")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "← Back to Projects" })).toHaveAttribute("href", "/");
  });

  it("renders job status, timestamps and export links", async () => {
    routedFetch([
      ["/api/projects/proj1/preflight", () => jsonResponse({ ready: true, blocking: [], warnings: [], scenes: [] })],
    ["/api/projects/proj1/jobs", () => jsonResponse([completedJob])],
      ["/api/projects/proj1", () => jsonResponse(project)],
      ["/media/", () => jsonResponse({}, 200)],
    ]);
    render(<ProjectPage />);
    expect(await screen.findByText("Completed")).toBeInTheDocument();
    expect(await screen.findByRole("link", { name: "Documentary (MP4)" })).toHaveAttribute(
      "href",
      expect.stringContaining("/media/proj1/exports/documentary_60s.mp4"),
    );
    expect(screen.getByRole("link", { name: "Short vertical (MP4)" })).toBeInTheDocument();
  });

  it("marks exports unavailable when the media file is missing", async () => {
    routedFetch([
      ["/api/projects/proj1/preflight", () => jsonResponse({ ready: true, blocking: [], warnings: [], scenes: [] })],
    ["/api/projects/proj1/jobs", () => jsonResponse([completedJob])],
      ["/api/projects/proj1", () => jsonResponse(project)],
      ["/media/", () => jsonResponse({ detail: "Not Found" }, 404)],
    ]);
    render(<ProjectPage />);
    expect(await screen.findByText("Documentary export unavailable on disk")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Documentary (MP4)" })).not.toBeInTheDocument();
  });

  it("disables render when preflight is blocked", async () => {
    routedFetch([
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
      ["/api/projects/proj1/jobs", () => jsonResponse([])],
      ["/api/projects/proj1", () => jsonResponse(project)],
    ]);
    render(<ProjectPage />);
    expect(await screen.findByText("Blocked")).toBeInTheDocument();
    expect(screen.getByText("Scene scene_01: Image file is missing.")).toBeInTheDocument();
    expect(screen.getByText("Scene scene_02 has no subtitle.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Render" })).toBeDisabled();
  });

  it("shows a failed job's sanitized error", async () => {
    const failedJob: Job = {
      ...completedJob,
      status: "FAILED",
      error: "RuntimeError: <path> failed: invalid data",
      output_documentary: null,
      output_short: null,
    };
    routedFetch([
      ["/api/projects/proj1/preflight", () => jsonResponse({ ready: true, blocking: [], warnings: [], scenes: [] })],
    ["/api/projects/proj1/jobs", () => jsonResponse([failedJob])],
      ["/api/projects/proj1", () => jsonResponse(project)],
    ]);
    render(<ProjectPage />);
    expect(await screen.findByText("Failed")).toBeInTheDocument();
    expect(screen.getByText("RuntimeError: <path> failed: invalid data")).toBeInTheDocument();
  });

  it("shows an error banner when the API is unreachable", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw new Error("connection refused");
      }),
    );
    render(<ProjectPage />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Cannot reach the E2MC API");
  });
});
