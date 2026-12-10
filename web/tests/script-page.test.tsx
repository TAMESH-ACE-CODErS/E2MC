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

  it("shows a not-configured notice when AI is disabled", async () => {
    routedFetch([
      ["/api/ai/status", () => jsonResponse({ enabled: false })],
      ["/script", () => jsonResponse(script)],
      ["/api/projects/proj1", () => jsonResponse(project)],
    ]);
    render(<ScriptPage />);
    expect(
      await screen.findByText("AI assistance is not configured on this server."),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Draft with AI" })).not.toBeInTheDocument();
  });

  it("generates a proposal, uses it as a draft and saves as DRAFT", async () => {
    const proposal = { title: "Moon Draft", content: "# Opening\nAI narration here.", model: "fake-1" };
    const fetchMock = routedFetch([
      ["/api/ai/status", () => jsonResponse({ enabled: true })],
      ["/script/assist", () => jsonResponse(proposal)],
      ["/script", () => jsonResponse({ detail: "No script yet for this project." }, 404)],
      ["/api/projects/proj1", () => jsonResponse(project)],
    ]);
    const user = userEvent.setup();
    render(<ScriptPage />);
    await screen.findByLabelText("Script content");
    expect(screen.getByText(/Sends your brief and script text to the configured AI provider/)).toBeInTheDocument();

    await user.type(screen.getByLabelText("Brief"), "A moon documentary");
    await user.click(screen.getByRole("button", { name: "Draft with AI" }));

    expect(await screen.findByText("Moon Draft")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Use as draft" }));

    expect(screen.getByLabelText("Title")).toHaveValue("Moon Draft");
    expect(screen.getByLabelText("Script content")).toHaveValue("# Opening\nAI narration here.");
    // Accepted proposals go through the recoverable local draft mechanism.
    expect(window.localStorage.getItem("e2mc:draft:script:proj1")).toContain("AI narration here.");

    await user.click(screen.getByRole("button", { name: "Save script" }));
    const put = fetchMock.mock.calls.find(([, init]) => (init as RequestInit | undefined)?.method === "PUT");
    expect(put).toBeTruthy();
    const body = String((put?.[1] as RequestInit).body);
    expect(body).toContain("AI narration here.");
    expect(body).toContain('"status":"DRAFT"');
  });

  it("discard leaves the editor unchanged", async () => {
    routedFetch([
      ["/api/ai/status", () => jsonResponse({ enabled: true })],
      ["/script/assist", () => jsonResponse({ title: "Other", content: "Replacement text.", model: "fake-1" })],
      ["/script", () => jsonResponse(script)],
      ["/api/projects/proj1", () => jsonResponse(project)],
    ]);
    const user = userEvent.setup();
    render(<ScriptPage />);
    await screen.findByLabelText("Script content");
    await user.type(screen.getByLabelText("Brief"), "Another angle");
    await user.click(screen.getByRole("button", { name: "Draft with AI" }));
    await screen.findByText("Other");
    await user.click(screen.getByRole("button", { name: "Discard" }));
    expect(screen.getByLabelText("Script content")).toHaveValue("The moon rises over the ridge.");
    expect(screen.queryByText("Other")).not.toBeInTheDocument();
  });

  it("requires confirmation before overwriting a dirty editor", async () => {
    window.localStorage.setItem(
      "e2mc:draft:script:proj1",
      JSON.stringify({ title: "Mine", content: "My unsaved text", status: "DRAFT" }),
    );
    routedFetch([
      ["/api/ai/status", () => jsonResponse({ enabled: true })],
      ["/script/assist", () => jsonResponse({ title: "AI Title", content: "AI replacement.", model: "fake-1" })],
      ["/script", () => jsonResponse(script)],
      ["/api/projects/proj1", () => jsonResponse(project)],
    ]);
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    const user = userEvent.setup();
    render(<ScriptPage />);
    await screen.findByLabelText("Script content");
    await user.type(screen.getByLabelText("Brief"), "Rewrite it");
    await user.click(screen.getByRole("button", { name: "Draft with AI" }));
    await screen.findByText("AI Title");
    await user.click(screen.getByRole("button", { name: "Use as draft" }));
    expect(screen.getByLabelText("Script content")).toHaveValue("My unsaved text");

    confirm.mockReturnValue(true);
    await user.click(screen.getByRole("button", { name: "Use as draft" }));
    expect(screen.getByLabelText("Script content")).toHaveValue("AI replacement.");
    confirm.mockRestore();
  });

  it("sends the current content in rewrite mode", async () => {
    const fetchMock = routedFetch([
      ["/api/ai/status", () => jsonResponse({ enabled: true })],
      ["/script/assist", () => jsonResponse({ title: "Opening", content: "Punchier line.", model: "fake-1" })],
      ["/script", () => jsonResponse(script)],
      ["/api/projects/proj1", () => jsonResponse(project)],
    ]);
    const user = userEvent.setup();
    render(<ScriptPage />);
    await screen.findByLabelText("Script content");
    await user.selectOptions(screen.getByLabelText("Mode"), "rewrite");
    await user.type(screen.getByLabelText("Rewrite instruction"), "Make it punchier");
    await user.click(screen.getByRole("button", { name: "Draft with AI" }));
    await screen.findByText("Punchier line.");

    const post = fetchMock.mock.calls.find(
      ([url, init]) =>
        String(url).includes("/script/assist") && (init as RequestInit | undefined)?.method === "POST",
    );
    expect(post).toBeTruthy();
    const body = String((post?.[1] as RequestInit).body);
    expect(body).toContain('"mode":"rewrite"');
    expect(body).toContain("The moon rises over the ridge.");
  });

  it("shows a visible error when the provider fails", async () => {
    routedFetch([
      ["/api/ai/status", () => jsonResponse({ enabled: true })],
      ["/script/assist", () => jsonResponse({ detail: "AI provider request failed." }, 502)],
      ["/script", () => jsonResponse(script)],
      ["/api/projects/proj1", () => jsonResponse(project)],
    ]);
    const user = userEvent.setup();
    render(<ScriptPage />);
    await screen.findByLabelText("Script content");
    await user.type(screen.getByLabelText("Brief"), "Anything");
    await user.click(screen.getByRole("button", { name: "Draft with AI" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("AI provider request failed.");
    expect(screen.getByLabelText("Script content")).toHaveValue("The moon rises over the ridge.");
  });
});
