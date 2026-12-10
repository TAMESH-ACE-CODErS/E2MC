import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import ScriptPage from "@/app/projects/[id]/script/page";

import { jsonResponse, project } from "./fixtures";

vi.mock("next/navigation", () => ({
  useParams: () => ({ id: "proj1" }),
  usePathname: () => "/projects/proj1/script",
}));

const script = {
  id: "script1",
  project_id: "proj1",
  title: "Opening",
  content: "The moon rises over the ridge.",
  status: "DRAFT" as const,
  word_count: 6,
  estimated_duration_seconds: 2.4,
  created_at: "2026-12-09T10:00:00Z",
  updated_at: "2026-12-09T10:00:00Z",
};

function routedFetch(routes: Array<[string, () => Response]>) {
  const mock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    for (const [fragment, handler] of routes) {
      if (url.includes(fragment)) return handler();
    }
    throw new Error(`Unexpected fetch ${method} ${url}`);
  });
  vi.stubGlobal("fetch", mock);
  return mock;
}

beforeEach(() => {
  window.localStorage.clear();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("Script page", () => {
  it("loads an existing script into the editor", async () => {
    routedFetch([
      ["/script", () => jsonResponse(script)],
      ["/api/projects/proj1", () => jsonResponse(project)],
    ]);
    render(<ScriptPage />);
    expect(await screen.findByLabelText("Title")).toHaveValue("Opening");
    expect(screen.getByLabelText("Script content")).toHaveValue("The moon rises over the ridge.");
    expect(screen.getByText(/6 words · ~2\.4s narration/)).toBeInTheDocument();
  });

  it("starts an empty editor when no script exists", async () => {
    routedFetch([
      ["/script", () => jsonResponse({ detail: "No script yet for this project." }, 404)],
      ["/api/projects/proj1", () => jsonResponse(project)],
    ]);
    render(<ScriptPage />);
    expect(await screen.findByLabelText("Script content")).toHaveValue("");
    expect(screen.getByText(/not saved yet/)).toBeInTheDocument();
  });

  it("saves the script through the API", async () => {
    const fetchMock = routedFetch([
      ["/script", () => jsonResponse(script)],
      ["/api/projects/proj1", () => jsonResponse(project)],
    ]);
    const user = userEvent.setup();
    render(<ScriptPage />);
    const editor = await screen.findByLabelText("Script content");
    await user.clear(editor);
    await user.type(editor, "A new opening line.");
    await user.click(screen.getByRole("button", { name: "Save script" }));

    expect(await screen.findByText("Script saved.")).toBeInTheDocument();
    const put = fetchMock.mock.calls.find(([, init]) => (init as RequestInit | undefined)?.method === "PUT");
    expect(put).toBeTruthy();
    expect(String((put?.[1] as RequestInit).body)).toContain("A new opening line.");
  });

  it("recovers an unsaved draft from local storage", async () => {
    window.localStorage.setItem(
      "e2mc:draft:script:proj1",
      JSON.stringify({ title: "Draft title", content: "Unsaved draft text", status: "IN_REVIEW" }),
    );
    routedFetch([
      ["/script", () => jsonResponse(script)],
      ["/api/projects/proj1", () => jsonResponse(project)],
    ]);
    render(<ScriptPage />);
    expect(await screen.findByText("Recovered unsaved draft from your last session.")).toBeInTheDocument();
    expect(screen.getByLabelText("Script content")).toHaveValue("Unsaved draft text");
    expect(screen.getByLabelText("Status")).toHaveValue("IN_REVIEW");
  });

  it("shows an error when the API is unreachable", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw new Error("connection refused");
      }),
    );
    render(<ScriptPage />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Cannot reach the E2MC API");
  });
});
