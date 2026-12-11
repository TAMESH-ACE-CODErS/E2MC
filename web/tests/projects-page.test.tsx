import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import ProjectsPage from "@/app/page";

import { jsonResponse, project } from "./fixtures";

vi.mock("next/navigation", () => ({
  usePathname: () => "/",
}));

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("Projects page", () => {
  it("shows a loading state followed by the empty state", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => jsonResponse([])));
    render(<ProjectsPage />);
    expect(screen.getByText("Loading projects…")).toBeInTheDocument();
    expect(await screen.findByText("No active projects")).toBeInTheDocument();
  });

  it("lists persisted projects with metadata", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => jsonResponse([project])));
    render(<ProjectsPage />);
    expect(await screen.findByRole("link", { name: "Lunar documentary" })).toBeInTheDocument();
    expect(document.querySelector(".row-meta")?.textContent).toContain("5 scenes");
    expect(screen.getByRole("link", { name: "Open" })).toHaveAttribute("href", "/projects/proj1");
    expect(screen.getByRole("link", { name: "Creator Studio" })).toHaveAttribute(
      "href",
      "/projects/proj1/create",
    );
  });

  it("shows an actionable error when the API is unreachable", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw new Error("connection refused");
      }),
    );
    render(<ProjectsPage />);
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Cannot reach the E2MC API");
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });

  it("creates a project and refreshes the list", async () => {
    const created = { ...project, name: "New doc" };
    const fetchMock = vi
      .fn<(input: RequestInfo | URL, init?: RequestInit) => Promise<Response>>()
      .mockResolvedValueOnce(jsonResponse([]))
      .mockResolvedValueOnce(jsonResponse(created))
      .mockResolvedValueOnce(jsonResponse([created]));
    vi.stubGlobal("fetch", fetchMock);

    const user = userEvent.setup();
    render(<ProjectsPage />);
    await screen.findByText("No active projects");
    await user.type(screen.getByLabelText("New project"), "New doc");
    await user.click(screen.getByRole("button", { name: "Create project" }));

    expect(await screen.findByRole("link", { name: "New doc" })).toBeInTheDocument();
    expect(await screen.findByRole("status")).toHaveTextContent('Project "New doc" created.');
    const post = fetchMock.mock.calls.find(([, init]) => init?.method === "POST");
    expect(post).toBeTruthy();
  });

  it("blocks duplicate submissions while creating", async () => {
    const created = { ...project, name: "Slow doc" };
    let resolvePost: (value: Response) => void = () => {};
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse([]))
      .mockImplementationOnce(() => new Promise<Response>((resolve) => (resolvePost = resolve)))
      .mockResolvedValueOnce(jsonResponse([created]));
    vi.stubGlobal("fetch", fetchMock);

    const user = userEvent.setup();
    render(<ProjectsPage />);
    await screen.findByText("No active projects");
    await user.type(screen.getByLabelText("New project"), "Slow doc");
    await user.click(screen.getByRole("button", { name: "Create project" }));

    const button = await screen.findByRole("button", { name: "Creating…" });
    expect(button).toBeDisabled();
    resolvePost(jsonResponse(created));
    expect(await screen.findByRole("link", { name: "Slow doc" })).toBeInTheDocument();
  });

  it("filters archived projects through the API", async () => {
    const fetchMock = vi.fn<(input: RequestInfo | URL, init?: RequestInit) => Promise<Response>>(
      async () => jsonResponse([]),
    );
    vi.stubGlobal("fetch", fetchMock);
    const user = userEvent.setup();
    render(<ProjectsPage />);
    await screen.findByText("No active projects");
    await user.click(screen.getByRole("button", { name: "Archived" }));
    expect(await screen.findByText("No archived projects")).toBeInTheDocument();
    const urls = fetchMock.mock.calls.map(([url]) => String(url));
    expect(urls.some((url) => url.includes("status=ARCHIVED"))).toBe(true);
  });
});
