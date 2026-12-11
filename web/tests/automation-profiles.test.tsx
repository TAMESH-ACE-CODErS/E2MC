import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import AutomationsPage from "@/app/projects/[id]/automations/page";

import { jsonResponse } from "./fixtures";

vi.mock("next/navigation", () => ({
  useParams: () => ({ id: "proj1" }),
  usePathname: () => "/projects/proj1/automations",
}));

const registryFixture = [
  {
    id: "original",
    version: 1,
    display_name: "Original",
    category: "clip",
    output_kind: null,
    aspect_ratio: null,
    target_width: null,
    target_height: null,
    resolution_policy: "source",
    crop_strategy: "none",
    caption_support: "none",
    audio_processing: "passthrough",
    rendering_implemented: true,
    available: true,
    description: "Source-aspect trim rendered by the current clip engine.",
  },
  {
    id: "shorts_9x16",
    version: 1,
    display_name: "Shorts (9:16)",
    category: "clip",
    output_kind: "shorts",
    aspect_ratio: "9:16",
    target_width: 1080,
    target_height: 1920,
    resolution_policy: "fixed",
    crop_strategy: "center_crop",
    caption_support: "none",
    audio_processing: "passthrough",
    rendering_implemented: false,
    available: true,
    description: "Registered for future use; vertical reframing — not yet implemented.",
  },
];

function profileFixture(overrides: Record<string, unknown> = {}) {
  return {
    id: "prof1",
    project_id: "proj1",
    name: "Podcast shorts",
    description: "",
    enabled: true,
    outputs: ["shorts"],
    output_counts: { shorts: 5 },
    min_duration_seconds: 20,
    max_duration_seconds: 180,
    theme: "Space interviews",
    audience: "",
    language: "en",
    edit_profile_ids: ["original"],
    schema_version: 1,
    created_at: "2026-12-10T10:00:00Z",
    updated_at: "2026-12-10T10:01:00Z",
    ...overrides,
  };
}

type Handler = (init?: RequestInit) => Response;

function routedFetch(
  profilesHandler: Handler,
  registryHandler: Handler = () => jsonResponse(registryFixture),
) {
  const mock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.includes("/api/edit-profiles")) return registryHandler(init);
    if (url.includes("/automation-profiles")) return profilesHandler(init);
    throw new Error(`Unexpected fetch ${init?.method ?? "GET"} ${url}`);
  });
  vi.stubGlobal("fetch", mock);
  return mock;
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("Automation profiles page", () => {
  it("shows honest execution limits and registry capability labels", async () => {
    routedFetch(() => jsonResponse([]));
    render(<AutomationsPage />);

    expect(await screen.findByText(/nothing in E2MC processes videos by itself/i)).toBeInTheDocument();
    expect(await screen.findByText("No automation profiles yet")).toBeInTheDocument();
    // Registry section: exactly one available-now profile, one registered-only.
    expect(screen.getAllByText("Available now")).toHaveLength(1);
    expect(screen.getAllByText("Registered — not yet supported")).toHaveLength(1);
    // No execution affordances may exist.
    expect(screen.queryByRole("button", { name: /run|execute|start automation/i })).not.toBeInTheDocument();
  });

  it("creates a profile through the real API with typed payload", async () => {
    let postedBody: Record<string, unknown> | null = null;
    let stored: unknown[] = [];
    routedFetch((init?: RequestInit) => {
      if (init?.method === "POST") {
        postedBody = JSON.parse(String(init.body)) as Record<string, unknown>;
        stored = [profileFixture(postedBody ?? {})];
        return jsonResponse(stored[0], 201);
      }
      return jsonResponse(stored);
    });
    const user = userEvent.setup();
    render(<AutomationsPage />);
    await screen.findByText("No automation profiles yet");

    await user.type(screen.getByLabelText("Profile name"), "Podcast shorts");
    await user.type(screen.getByLabelText("Theme / topic"), "Space interviews");
    await user.click(screen.getByLabelText("Shorts"));
    const countInput = screen.getByLabelText("How many shorts per run");
    await user.clear(countInput);
    await user.type(countInput, "5");
    await user.click(screen.getByRole("button", { name: "Save profile" }));

    expect(await screen.findByText("Podcast shorts")).toBeInTheDocument();
    expect(postedBody).toMatchObject({
      name: "Podcast shorts",
      outputs: ["shorts"],
      output_counts: { shorts: 5 },
      theme: "Space interviews",
      enabled: true,
    });
    expect(screen.getByText(/Shorts ×5/)).toBeInTheDocument();
  });

  it("blocks empty names client-side without calling the API", async () => {
    const fetchMock = routedFetch(() => jsonResponse([]));
    const user = userEvent.setup();
    render(<AutomationsPage />);
    await screen.findByText("No automation profiles yet");

    await user.click(screen.getByRole("button", { name: "Save profile" }));
    expect(await screen.findByText("Give this profile a name.")).toBeInTheDocument();
    const posts = fetchMock.mock.calls.filter(([, init]) => init?.method === "POST");
    expect(posts).toHaveLength(0);
  });

  it("maps server 422 field errors onto the form", async () => {
    routedFetch((init?: RequestInit) => {
      if (init?.method === "POST") {
        return jsonResponse(
          {
            detail: [
              {
                type: "string_too_long",
                loc: ["body", "name"],
                msg: "String should have at most 200 characters",
              },
            ],
          },
          422,
        );
      }
      return jsonResponse([]);
    });
    const user = userEvent.setup();
    render(<AutomationsPage />);
    await screen.findByText("No automation profiles yet");

    await user.type(screen.getByLabelText("Profile name"), "Anything");
    await user.click(screen.getByRole("button", { name: "Save profile" }));

    expect(
      await screen.findByText("String should have at most 200 characters"),
    ).toBeInTheDocument();
  });

  it("edits an existing profile and patches it", async () => {
    let patchedBody: Record<string, unknown> | null = null;
    let stored = [profileFixture()];
    routedFetch((init?: RequestInit) => {
      if (init?.method === "PATCH") {
        patchedBody = JSON.parse(String(init.body)) as Record<string, unknown>;
        stored = [profileFixture({ name: "Renamed profile" })];
        return jsonResponse(stored[0]);
      }
      return jsonResponse(stored);
    });
    const user = userEvent.setup();
    render(<AutomationsPage />);

    await user.click(await screen.findByRole("button", { name: "Edit" }));
    const nameInput = screen.getByLabelText("Profile name");
    expect(nameInput).toHaveValue("Podcast shorts");
    await user.clear(nameInput);
    await user.type(nameInput, "Renamed profile");
    await user.click(screen.getByRole("button", { name: "Save changes" }));

    expect(await screen.findByText("Renamed profile")).toBeInTheDocument();
    expect(patchedBody).toMatchObject({ name: "Renamed profile" });
  });

  it("deletes a profile only after confirmation", async () => {
    let deleted = false;
    let stored = [profileFixture()];
    routedFetch((init?: RequestInit) => {
      if (init?.method === "DELETE") {
        deleted = true;
        stored = [];
        return jsonResponse(null, 204);
      }
      return jsonResponse(stored);
    });
    vi.stubGlobal("confirm", vi.fn(() => false));
    const user = userEvent.setup();
    render(<AutomationsPage />);

    await user.click(await screen.findByRole("button", { name: "Delete" }));
    expect(deleted).toBe(false); // declined confirmation: nothing sent

    vi.stubGlobal("confirm", vi.fn(() => true));
    await user.click(screen.getByRole("button", { name: "Delete" }));
    expect(await screen.findByText("No automation profiles yet")).toBeInTheDocument();
    expect(deleted).toBe(true);
  });
});
