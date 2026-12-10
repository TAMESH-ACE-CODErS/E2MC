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
});
