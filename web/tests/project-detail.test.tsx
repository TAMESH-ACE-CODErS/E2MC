import { render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import ProjectPage from "@/app/projects/[id]/page";

import { jsonResponse, project } from "./fixtures";

vi.mock("next/navigation", () => ({
  useParams: () => ({ id: "proj1" }),
  usePathname: () => "/projects/proj1",
}));

function routedFetch(routes: Array<[fragment: string, handler: () => Response]>) {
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

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("Project details page", () => {
  it("renders project details and the storyboard", async () => {
    routedFetch([["/api/projects/proj1", () => jsonResponse(project)]]);
    render(<ProjectPage />);
    expect(await screen.findByRole("heading", { name: "Lunar documentary" })).toBeInTheDocument();
    expect(screen.getByLabelText("Storyboard JSON")).toBeInTheDocument();
    expect(screen.getByText(/5 scenes · 60s documentary/)).toBeInTheDocument();
  });

  it("links to every project workspace", async () => {
    routedFetch([["/api/projects/proj1", () => jsonResponse(project)]]);
    render(<ProjectPage />);
    const assets = await screen.findAllByRole("link", { name: "Assets" });
    expect(assets.some((link) => link.getAttribute("href") === "/projects/proj1/assets")).toBe(true);
    const production = screen.getAllByRole("link", { name: "Production" });
    expect(production.some((link) => link.getAttribute("href") === "/projects/proj1/production")).toBe(true);
  });

  it("shows real source counts on the Creator Studio card", async () => {
    const sources = [
      { id: "s1", status: "COMPLETED" },
      { id: "s2", status: "COMPLETED" },
      { id: "s3", status: "RUNNING" },
    ];
    routedFetch([
      ["/sources", () => jsonResponse(sources)],
      ["/api/projects/proj1", () => jsonResponse(project)],
    ]);
    render(<ProjectPage />);
    expect(await screen.findByText(/3 source videos · 2 ready · 1 processing/)).toBeInTheDocument();
  });

  it("reports unavailable source status instead of inventing zeroes", async () => {
    routedFetch([
      ["/sources", () => jsonResponse({ detail: "boom" }, 500)],
      ["/api/projects/proj1", () => jsonResponse(project)],
    ]);
    render(<ProjectPage />);
    expect(await screen.findByText("Source status unavailable")).toBeInTheDocument();
  });

  it("shows a not-found state for invalid project ids", async () => {
    routedFetch([["/api/projects/proj1", () => jsonResponse({ detail: "Project not found." }, 404)]]);
    render(<ProjectPage />);
    expect(await screen.findByText("Project not found")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "← Back to Projects" })).toHaveAttribute("href", "/");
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
