import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import AssetsPage from "@/app/projects/[id]/assets/page";
import type { Asset } from "@/lib/types";

import { jsonResponse, project } from "./fixtures";

vi.mock("next/navigation", () => ({
  useParams: () => ({ id: "proj1" }),
  usePathname: () => "/projects/proj1/assets",
}));

function asset(overrides: Partial<Asset> = {}): Asset {
  return {
    id: "asset1",
    filename: "abc123.png",
    original_name: "lunar-surface.png",
    format: "PNG",
    width: 1920,
    height: 1080,
    path: "C:\\data\\projects\\proj1\\assets\\abc123.png",
    media_ref: "proj1/assets/abc123.png",
    size_bytes: 2048,
    created_at: "2026-12-09T10:00:00Z",
    used_by_scene_ids: [],
    missing: false,
    ...overrides,
  };
}

function routedFetch(routes: Array<[string, (init?: RequestInit) => Response | Promise<Response>]>) {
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

const projectRoute: [string, () => Response] = ["/api/projects/proj1", () => jsonResponse(project)];

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("Assets page", () => {
  it("lists assets with usage and metadata", async () => {
    routedFetch([
      ["/api/projects/proj1/assets", () => jsonResponse([asset({ used_by_scene_ids: ["scene_01"] })])],
      projectRoute,
    ]);
    render(<AssetsPage />);
    expect(await screen.findByText("lunar-surface.png")).toBeInTheDocument();
    expect(screen.getByText("1920×1080 · 2.0 KB · PNG")).toBeInTheDocument();
    expect(screen.getByText("1 scene")).toBeInTheDocument();
    expect(screen.getByText("scene_01")).toBeInTheDocument();
  });

  it("filters to unused assets", async () => {
    routedFetch([
      [
        "/api/projects/proj1/assets",
        () =>
          jsonResponse([
            asset({ id: "a1", filename: "a.png", original_name: "used.png", used_by_scene_ids: ["scene_01"] }),
            asset({ id: "a2", filename: "b.png", original_name: "unused.png" }),
          ]),
      ],
      projectRoute,
    ]);
    const user = userEvent.setup();
    render(<AssetsPage />);
    await screen.findByText("used.png");
    await user.click(screen.getByRole("button", { name: "Unused" }));
    expect(screen.getByText("unused.png")).toBeInTheDocument();
    expect(screen.queryByText("used.png")).not.toBeInTheDocument();
  });

  it("deletes an unused asset after confirmation", async () => {
    const fetchMock = routedFetch([
      ["/api/projects/proj1/assets/abc123.png", () => jsonResponse({}, 204)],
      ["/api/projects/proj1/assets", () => jsonResponse([asset()])],
      projectRoute,
    ]);
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const user = userEvent.setup();
    render(<AssetsPage />);
    await screen.findByText("lunar-surface.png");
    await user.click(screen.getByRole("button", { name: "Delete" }));
    expect(await screen.findByText("Deleted lunar-surface.png.")).toBeInTheDocument();
    expect(
      fetchMock.mock.calls.some(
        ([url, init]) =>
          String(url).includes("/assets/abc123.png") &&
          (init as RequestInit | undefined)?.method === "DELETE",
      ),
    ).toBe(true);
  });

  it("explains a blocked delete for an in-use asset", async () => {
    routedFetch([
      [
        "/api/projects/proj1/assets/abc123.png",
        () =>
          jsonResponse(
            { detail: { message: "Asset is assigned to scenes.", scene_ids: ["scene_01"] } },
            409,
          ),
      ],
      ["/api/projects/proj1/assets", () => jsonResponse([asset()])],
      projectRoute,
    ]);
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const user = userEvent.setup();
    render(<AssetsPage />);
    await screen.findByText("lunar-surface.png");
    await user.click(screen.getByRole("button", { name: "Delete" }));
    expect(
      await screen.findByText("This asset is in use and cannot be deleted. Unassign it from its scenes first."),
    ).toBeInTheDocument();
  });

  it("uploads a file and refreshes the library", async () => {
    let uploaded = false;
    const fetchMock = routedFetch([
      [
        "/api/projects/proj1/assets",
        (init) => {
          if (init?.method === "POST") {
            uploaded = true;
            return jsonResponse(asset(), 201);
          }
          return jsonResponse(uploaded ? [asset()] : []);
        },
      ],
      projectRoute,
    ]);
    const user = userEvent.setup();
    render(<AssetsPage />);
    await screen.findByText("No assets yet");

    const file = new File([new Uint8Array([1, 2, 3])], "lunar-surface.png", { type: "image/png" });
    await user.upload(screen.getByLabelText("Upload the first image"), file);

    expect(await screen.findByText("Uploaded lunar-surface.png.")).toBeInTheDocument();
    expect(await screen.findByText("lunar-surface.png")).toBeInTheDocument();
    expect(
      fetchMock.mock.calls.some(
        ([, init]) => (init as RequestInit | undefined)?.method === "POST",
      ),
    ).toBe(true);
  });
});
