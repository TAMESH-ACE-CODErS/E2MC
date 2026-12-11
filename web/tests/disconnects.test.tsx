import { render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { SourceVideos } from "@/components/SourceVideos";
import { ApiError, api } from "@/lib/api";

afterEach(() => {
  vi.unstubAllGlobals();
});

function abortError(): Error {
  const err = new Error("The operation was aborted");
  err.name = "AbortError";
  return err;
}

describe("API abort handling", () => {
  it("propagates caller aborts instead of reporting an API failure", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw abortError();
      }),
    );
    const controller = new AbortController();
    await expect(api.listSources("proj1", controller.signal)).rejects.toMatchObject({
      name: "AbortError",
    });
    await expect(api.listSources("proj1", controller.signal)).rejects.not.toBeInstanceOf(ApiError);
  });

  it("still reports genuine network failures as ApiError", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw new TypeError("fetch failed");
      }),
    );
    const err = await api.listSources("proj1").then(
      () => null,
      (e: unknown) => e,
    );
    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).status).toBe(0);
  });
});

describe("SourceVideos polling lifecycle", () => {
  it("aborts in-flight requests on unmount", async () => {
    const signals: Record<string, AbortSignal | undefined> = {};
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.includes("/sources")) signals.sources = init?.signal ?? undefined;
        if (url.includes("/ai/status")) signals.ai = init?.signal ?? undefined;
        return new Promise<Response>(() => {}); // pending until aborted
      }),
    );

    const { unmount } = render(<SourceVideos projectId="proj1" />);
    expect(await screen.findByText("Loading source videos…")).toBeInTheDocument();
    expect(signals.sources).toBeInstanceOf(AbortSignal);
    expect(signals.ai).toBeInstanceOf(AbortSignal);

    unmount();
    expect(signals.sources?.aborted).toBe(true);
    expect(signals.ai?.aborted).toBe(true);
  });
});
