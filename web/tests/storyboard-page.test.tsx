import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import StoryboardPage from "@/app/projects/[id]/storyboard/page";
import type { SceneList } from "@/lib/types";

import { jsonResponse, project } from "./fixtures";

vi.mock("next/navigation", () => ({
  useParams: () => ({ id: "proj1" }),
  usePathname: () => "/projects/proj1/storyboard",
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
        title: null,
        subtitle: "The city wakes.",
        duration_seconds: 12,
        image: { type: "generated", width: 1920, height: 1080, seed: 12 },
        start_seconds: 12,
      },
    ],
    total_duration_seconds: 24,
    short_source_scene_id: "scene_01",
  };
}

function routedFetch(routes: Array<[string, () => Response]>) {
  const mock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    for (const [fragment, handler] of routes) {
      if (url.includes(fragment)) return handler();
    }
    throw new Error(`Unexpected fetch ${init?.method ?? "GET"} ${url}`);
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

describe("Storyboard page", () => {
  it("lists scenes and selects the first one", async () => {
    routedFetch([
      ["/scenes", () => jsonResponse(sceneList())],
      ["/api/projects/proj1", () => jsonResponse(project)],
    ]);
    render(<StoryboardPage />);
    expect(await screen.findByRole("button", { name: /Opening/ })).toBeInTheDocument();
    expect(screen.getByText("2 scenes · 24s total", { exact: false })).toBeInTheDocument();
    expect(screen.getByLabelText("Title")).toHaveValue("Opening");
    expect(screen.getByLabelText("Duration (seconds)")).toHaveValue(12);
  });

  it("saves edited scene fields", async () => {
    const fetchMock = routedFetch([
      ["/scenes", () => jsonResponse(sceneList())],
      ["/api/projects/proj1", () => jsonResponse(project)],
    ]);
    const user = userEvent.setup();
    render(<StoryboardPage />);
    const subtitle = await screen.findByLabelText("Subtitle / narration");
    await user.clear(subtitle);
    await user.type(subtitle, "Updated narration");
    await user.click(screen.getByRole("button", { name: "Save scene" }));

    expect(await screen.findByText("Scene saved.")).toBeInTheDocument();
    const patch = fetchMock.mock.calls.find(([, init]) => (init as RequestInit | undefined)?.method === "PATCH");
    expect(patch).toBeTruthy();
    expect(String((patch?.[1] as RequestInit).body)).toContain("Updated narration");
  });

  it("reorders scenes", async () => {
    const fetchMock = routedFetch([
      ["/scenes", () => jsonResponse(sceneList())],
      ["/api/projects/proj1", () => jsonResponse(project)],
    ]);
    const user = userEvent.setup();
    render(<StoryboardPage />);
    await screen.findByRole("button", { name: /Opening/ });
    await user.click(screen.getByRole("button", { name: "Move scene 2 up" }));
    const reorder = fetchMock.mock.calls.find(([url]) => String(url).includes("/reorder"));
    expect(reorder).toBeTruthy();
  });

  it("previews a script import without applying it", async () => {
    routedFetch([
      ["/scenes/import/preview", () =>
        jsonResponse({
          mode: "append",
          scenes: [
            {
              id: "scene_03",
              title: "New section",
              subtitle: "Imported line.",
              duration_seconds: 5,
              image: { type: "generated", width: 1920, height: 1080, seed: 200 },
              start_seconds: 0,
            },
          ],
          total_duration_seconds: 5,
        })],
      ["/scenes", () => jsonResponse(sceneList())],
      ["/api/projects/proj1", () => jsonResponse(project)],
    ]);
    const user = userEvent.setup();
    render(<StoryboardPage />);
    await screen.findByRole("button", { name: /Opening/ });
    await user.click(screen.getByRole("button", { name: "Import from script" }));
    expect(await screen.findByText("Import preview (append)")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Apply append import" })).toBeInTheDocument();
  });

  it("recovers an unsaved scene draft", async () => {
    window.localStorage.setItem(
      "e2mc:draft:scene:proj1:scene_01",
      JSON.stringify({
        title: "Draft scene",
        subtitle: "Draft subtitle",
        duration: "9",
        imageType: "generated",
        seed: "11",
        imagePath: "",
      }),
    );
    routedFetch([
      ["/scenes", () => jsonResponse(sceneList())],
      ["/api/projects/proj1", () => jsonResponse(project)],
    ]);
    render(<StoryboardPage />);
    expect(await screen.findByText("Recovered unsaved scene draft.")).toBeInTheDocument();
    expect(screen.getByLabelText("Title")).toHaveValue("Draft scene");
    expect(screen.getByLabelText("Duration (seconds)")).toHaveValue(9);
  });

  it("uploads a local image and previews it", async () => {
    const asset = {
      id: "asset1",
      filename: "abc123.png",
      original_name: "visual.png",
      format: "PNG",
      width: 32,
      height: 32,
      path: "C:\\data\\projects\\proj1\\assets\\abc123.png",
      media_ref: "proj1/assets/abc123.png",
      size_bytes: 100,
      created_at: "2026-12-09T10:00:00Z",
      used_by_scene_ids: [],
      missing: false,
    };
    const fetchMock = routedFetch([
      ["/assets", () => jsonResponse(asset, 201)],
      ["/scenes", () => jsonResponse(sceneList())],
      ["/api/projects/proj1", () => jsonResponse(project)],
    ]);
    const user = userEvent.setup();
    render(<StoryboardPage />);
    await screen.findByRole("button", { name: /Opening/ });
    await user.selectOptions(screen.getByLabelText("Image source"), "local");
    const file = new File([new Uint8Array([1, 2, 3])], "visual.png", { type: "image/png" });
    await user.upload(screen.getByLabelText("Local image"), file);
    expect(await screen.findByText(/Uploaded visual\.png/)).toBeInTheDocument();
    expect(screen.getByAltText("Assigned scene visual")).toHaveAttribute(
      "src",
      expect.stringContaining("/media/proj1/assets/abc123.png"),
    );
    expect(fetchMock.mock.calls.some(([url]) => String(url).includes("/assets"))).toBe(true);
  });

  it("assigns a library asset by id and saves it", async () => {
    const asset = {
      id: "asset1",
      filename: "abc123.png",
      original_name: "visual.png",
      format: "PNG",
      width: 32,
      height: 32,
      path: "C:\\data\\projects\\proj1\\assets\\abc123.png",
      media_ref: "proj1/assets/abc123.png",
      size_bytes: 100,
      created_at: "2026-12-09T10:00:00Z",
      used_by_scene_ids: [],
      missing: false,
    };
    const fetchMock = routedFetch([
      ["/api/projects/proj1/assets", () => jsonResponse([asset])],
      ["/scenes", () => jsonResponse(sceneList())],
      ["/api/projects/proj1", () => jsonResponse(project)],
    ]);
    const user = userEvent.setup();
    render(<StoryboardPage />);
    await screen.findByRole("button", { name: /Opening/ });
    await user.selectOptions(screen.getByLabelText("Image source"), "local");
    await user.click(screen.getByRole("button", { name: "Choose from library" }));
    await user.click(await screen.findByRole("button", { name: /visual\.png/ }));
    expect(await screen.findByText(/Selected visual\.png/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Save scene" }));

    const patch = fetchMock.mock.calls.find(
      ([, init]) => (init as RequestInit | undefined)?.method === "PATCH",
    );
    expect(patch).toBeTruthy();
    const body = String((patch?.[1] as RequestInit).body);
    expect(body).toContain('"asset_id":"asset1"');
    expect(body).not.toContain("image_path");
  });

  it("shows AI-not-configured notice and disables the AI button", async () => {
    routedFetch([
      ["/api/ai/status", () => jsonResponse({ enabled: false })],
      ["/scenes", () => jsonResponse(sceneList())],
      ["/api/projects/proj1", () => jsonResponse(project)],
    ]);
    render(<StoryboardPage />);
    expect(
      await screen.findAllByText("AI assistance is not configured on this server."),
    ).toBeTruthy();
    expect(screen.getByRole("button", { name: "Draft with AI" })).toBeDisabled();
    // Deterministic import remains available.
    expect(screen.getByRole("button", { name: "Import from script" })).toBeEnabled();
  });

  it("previews an AI draft, edits it and applies append", async () => {
    const proposal = {
      scenes: [
        { title: "AI Opening", subtitle: "AI narration one.", duration_seconds: 5, seed: 31 },
        { title: "AI Second", subtitle: "AI narration two.", duration_seconds: 7, seed: 32 },
      ],
      total_duration_seconds: 12,
      model: "fake-1",
    };
    const fetchMock = routedFetch([
      ["/api/ai/status", () => jsonResponse({ enabled: true })],
      ["/storyboard/assist", () => jsonResponse(proposal)],
      ["/scenes/import/ai/apply", () => jsonResponse(sceneList())],
      ["/scenes", () => jsonResponse(sceneList())],
      ["/api/projects/proj1", () => jsonResponse(project)],
    ]);
    const user = userEvent.setup();
    render(<StoryboardPage />);
    await screen.findByRole("button", { name: /Opening/ });
    expect(screen.getByText(/Sends your script text to the configured AI provider/)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Draft with AI" }));
    expect(await screen.findByDisplayValue("AI Opening")).toBeInTheDocument();

    const subtitle = screen.getByLabelText("Subtitle for proposed scene 1");
    await user.clear(subtitle);
    await user.type(subtitle, "Edited narration.");
    await user.click(screen.getByRole("button", { name: "Apply append AI draft" }));

    expect(await screen.findByText(/AI storyboard applied \(append\)/)).toBeInTheDocument();
    const apply = fetchMock.mock.calls.find(([url]) => String(url).includes("/import/ai/apply"));
    expect(apply).toBeTruthy();
    const body = String((apply?.[1] as RequestInit).body);
    expect(body).toContain('"mode":"append"');
    expect(body).toContain("Edited narration.");
  });

  it("discard leaves the storyboard unchanged", async () => {
    routedFetch([
      ["/api/ai/status", () => jsonResponse({ enabled: true })],
      [
        "/storyboard/assist",
        () => jsonResponse({ scenes: [{ title: "X", subtitle: "Y.", duration_seconds: 4, seed: 1 }], total_duration_seconds: 4, model: "fake-1" }),
      ],
      ["/scenes", () => jsonResponse(sceneList())],
      ["/api/projects/proj1", () => jsonResponse(project)],
    ]);
    const user = userEvent.setup();
    render(<StoryboardPage />);
    await screen.findByRole("button", { name: /Opening/ });
    await user.click(screen.getByRole("button", { name: "Draft with AI" }));
    await screen.findByDisplayValue("X");
    await user.click(screen.getByRole("button", { name: "Discard" }));
    expect(screen.queryByDisplayValue("X")).not.toBeInTheDocument();
    expect(screen.getByText(/2 scenes · 24s total/)).toBeInTheDocument();
  });

  it("requires confirmation before replacing with an AI draft", async () => {
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    const fetchMock = routedFetch([
      ["/api/ai/status", () => jsonResponse({ enabled: true })],
      [
        "/storyboard/assist",
        () => jsonResponse({ scenes: [{ title: "X", subtitle: "Y.", duration_seconds: 4, seed: 1 }], total_duration_seconds: 4, model: "fake-1" }),
      ],
      ["/scenes/import/ai/apply", () => jsonResponse(sceneList())],
      ["/scenes", () => jsonResponse(sceneList())],
      ["/api/projects/proj1", () => jsonResponse(project)],
    ]);
    const user = userEvent.setup();
    render(<StoryboardPage />);
    await screen.findByRole("button", { name: /Opening/ });
    await user.selectOptions(screen.getByLabelText("Import mode"), "replace");
    await user.click(screen.getByRole("button", { name: "Draft with AI" }));
    await screen.findByDisplayValue("X");
    const apply = screen.getByRole("button", { name: "Apply replace AI draft" });
    await user.click(apply);
    expect(
      fetchMock.mock.calls.some(([url]) => String(url).includes("/import/ai/apply")),
    ).toBe(false);

    confirm.mockReturnValue(true);
    await user.click(apply);
    expect(await screen.findByText(/AI storyboard applied \(replace\)/)).toBeInTheDocument();
    confirm.mockRestore();
  });

  it("shows a provider failure without touching the storyboard", async () => {
    routedFetch([
      ["/api/ai/status", () => jsonResponse({ enabled: true })],
      ["/storyboard/assist", () => jsonResponse({ detail: "AI provider timed out. Please try again." }, 504)],
      ["/scenes", () => jsonResponse(sceneList())],
      ["/api/projects/proj1", () => jsonResponse(project)],
    ]);
    const user = userEvent.setup();
    render(<StoryboardPage />);
    await screen.findByRole("button", { name: /Opening/ });
    await user.click(screen.getByRole("button", { name: "Draft with AI" }));
    const alerts = await screen.findAllByRole("alert");
    expect(alerts.some((el) => el.textContent?.includes("timed out"))).toBe(true);
    expect(screen.getByText(/2 scenes · 24s total/)).toBeInTheDocument();
  });

  it("shows a conflict message and preserves the edit when a save is stale", async () => {
    const seenHeaders: Array<Record<string, string> | undefined> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = init?.method ?? "GET";
        if (url.includes("/scenes/scene_01") && method === "PATCH") {
          seenHeaders.push(init?.headers as Record<string, string> | undefined);
          return jsonResponse(
            { detail: "Storyboard changed since it was loaded. Refresh the storyboard and try again." },
            409,
          );
        }
        if (url.includes("/api/ai/status")) return jsonResponse({ enabled: false });
        if (url.includes("/scenes")) return jsonResponse({ ...sceneList(), document_revision: "rev-1" });
        if (url.includes("/api/projects/proj1")) return jsonResponse(project);
        throw new Error(`Unexpected fetch ${method} ${url}`);
      }),
    );
    const user = userEvent.setup();
    render(<StoryboardPage />);
    const subtitle = await screen.findByLabelText("Subtitle / narration");
    await user.clear(subtitle);
    await user.type(subtitle, "My unsaved edit");
    await user.click(screen.getByRole("button", { name: "Save scene" }));

    const alerts = await screen.findAllByRole("alert");
    expect(
      alerts.some((el) => el.textContent?.includes("Storyboard changed since you loaded it")),
    ).toBe(true);
    expect(seenHeaders[0]?.["X-Storyboard-Revision"]).toBe("rev-1");
    // The unsaved editor content is still there for the user to retry with.
    expect(screen.getByLabelText("Subtitle / narration")).toHaveValue("My unsaved edit");
  });

  it("refines a scene into the editor draft and saves it", async () => {
    const proposal = {
      title: "Refined Opening",
      subtitle: "Refined narration here.",
      duration_seconds: 9,
      model: "fake-1",
    };
    const fetchMock = routedFetch([
      ["/api/ai/status", () => jsonResponse({ enabled: true })],
      ["/scenes/scene_01/assist", () => jsonResponse(proposal)],
      ["/scenes", () => jsonResponse(sceneList())],
      ["/api/projects/proj1", () => jsonResponse(project)],
    ]);
    const user = userEvent.setup();
    render(<StoryboardPage />);
    await screen.findByRole("button", { name: /Opening/ });
    expect(
      screen.getByText(/Sends this scene and its neighbours to the configured AI provider/),
    ).toBeInTheDocument();

    await user.type(
      screen.getByLabelText("Refinement instruction (optional)"),
      "Make it punchier",
    );
    await user.click(screen.getByRole("button", { name: "Refine with AI" }));

    const proposedSubtitle = await screen.findByLabelText("Proposed narration");
    expect(screen.getByLabelText("Proposed title")).toHaveValue("Refined Opening");
    await user.clear(proposedSubtitle);
    await user.type(proposedSubtitle, "Edited proposal text.");
    await user.click(screen.getByRole("button", { name: "Use in editor" }));

    expect(screen.getByLabelText("Title")).toHaveValue("Refined Opening");
    expect(screen.getByLabelText("Subtitle / narration")).toHaveValue("Edited proposal text.");
    expect(screen.getByLabelText("Duration (seconds)")).toHaveValue(9);
    // Use-in-editor goes through the recoverable local draft mechanism.
    expect(window.localStorage.getItem("e2mc:draft:scene:proj1:scene_01")).toContain(
      "Edited proposal text.",
    );

    await user.click(screen.getByRole("button", { name: "Save scene" }));
    const patch = fetchMock.mock.calls.find(
      ([, init]) => (init as RequestInit | undefined)?.method === "PATCH",
    );
    expect(patch).toBeTruthy();
    expect(String((patch?.[1] as RequestInit).body)).toContain("Edited proposal text.");
  });

  it("discard leaves the scene editor unchanged", async () => {
    routedFetch([
      ["/api/ai/status", () => jsonResponse({ enabled: true })],
      [
        "/scenes/scene_01/assist",
        () =>
          jsonResponse({
            title: "Other",
            subtitle: "Replacement narration.",
            duration_seconds: 4,
            model: "fake-1",
          }),
      ],
      ["/scenes", () => jsonResponse(sceneList())],
      ["/api/projects/proj1", () => jsonResponse(project)],
    ]);
    const user = userEvent.setup();
    render(<StoryboardPage />);
    await screen.findByRole("button", { name: /Opening/ });
    await user.click(screen.getByRole("button", { name: "Refine with AI" }));
    await screen.findByLabelText("Proposed narration");
    await user.click(screen.getByRole("button", { name: "Discard" }));
    expect(screen.getByLabelText("Subtitle / narration")).toHaveValue("The moon rises.");
    expect(screen.queryByLabelText("Proposed narration")).not.toBeInTheDocument();
  });

  it("shows a refinement failure without touching the editor", async () => {
    routedFetch([
      ["/api/ai/status", () => jsonResponse({ enabled: true })],
      [
        "/scenes/scene_01/assist",
        () => jsonResponse({ detail: "AI provider timed out. Please try again." }, 504),
      ],
      ["/scenes", () => jsonResponse(sceneList())],
      ["/api/projects/proj1", () => jsonResponse(project)],
    ]);
    const user = userEvent.setup();
    render(<StoryboardPage />);
    await screen.findByRole("button", { name: /Opening/ });
    await user.click(screen.getByRole("button", { name: "Refine with AI" }));
    const alerts = await screen.findAllByRole("alert");
    expect(alerts.some((el) => el.textContent?.includes("timed out"))).toBe(true);
    expect(screen.getByLabelText("Subtitle / narration")).toHaveValue("The moon rises.");
  });

  it("disables refinement when AI is not configured", async () => {
    routedFetch([
      ["/api/ai/status", () => jsonResponse({ enabled: false })],
      ["/scenes", () => jsonResponse(sceneList())],
      ["/api/projects/proj1", () => jsonResponse(project)],
    ]);
    render(<StoryboardPage />);
    await screen.findByRole("button", { name: /Opening/ });
    expect(
      await screen.findAllByText("AI assistance is not configured on this server."),
    ).toBeTruthy();
    expect(screen.getByRole("button", { name: "Refine with AI" })).toBeDisabled();
  });

  it("ignores a refinement response that arrives after switching scenes", async () => {
    const pending: { resolve?: () => void } = {};
    const proposal = {
      title: "Scene One Proposal",
      subtitle: "Belongs to scene one.",
      duration_seconds: 8,
      model: "fake-1",
    };
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = init?.method ?? "GET";
        if (url.includes("/scenes/scene_01/assist")) {
          return new Promise<Response>((resolve) => {
            pending.resolve = () => resolve(jsonResponse(proposal));
          });
        }
        if (url.includes("/api/ai/status")) return jsonResponse({ enabled: true });
        if (url.includes("/scenes")) return jsonResponse(sceneList());
        if (url.includes("/api/projects/proj1")) return jsonResponse(project);
        throw new Error(`Unexpected fetch ${method} ${url}`);
      }),
    );
    const user = userEvent.setup();
    render(<StoryboardPage />);
    await screen.findByRole("button", { name: /Opening/ });
    await user.click(screen.getByRole("button", { name: "Refine with AI" }));
    // Switch scenes while the request is still in flight.
    await user.click(screen.getByRole("button", { name: /Scene 2/ }));
    pending.resolve?.();
    await new Promise((r) => setTimeout(r, 300));

    // The stale proposal must not appear in (or apply to) scene 2's editor.
    expect(screen.queryByLabelText("Proposed narration")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Subtitle / narration")).toHaveValue("The city wakes.");
  });
});
