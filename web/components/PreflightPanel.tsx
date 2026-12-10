"use client";

import type { Preflight } from "@/lib/types";

export function PreflightPanel({ preflight }: { preflight: Preflight | null }) {
  if (!preflight) {
    return (
      <div className="preflight" aria-live="polite">
        <div className="preflight-head">
          <span className="chip">Checking</span>
          <span className="row-meta">Preflight is loading…</span>
        </div>
      </div>
    );
  }

  const readyCount = preflight.scenes.filter((scene) => scene.status === "READY").length;

  return (
    <div className="preflight" aria-live="polite">
      <div className="preflight-head">
        <span className={`chip chip-${preflight.ready ? "completed" : "failed"}`}>
          {preflight.ready ? "Ready to render" : "Blocked"}
        </span>
        <span className="row-meta">
          {readyCount}/{preflight.scenes.length} scenes ready
        </span>
      </div>
      {preflight.blocking.length > 0 && (
        <ul className="preflight-list preflight-blocking">
          {preflight.blocking.map((item) => (
            <li key={item}>{item}</li>
          ))}
        </ul>
      )}
      {preflight.warnings.length > 0 && (
        <ul className="preflight-list preflight-warning">
          {preflight.warnings.map((item) => (
            <li key={item}>{item}</li>
          ))}
        </ul>
      )}
      {preflight.scenes.some((scene) => scene.status !== "READY") && (
        <div className="scene-status-list">
          {preflight.scenes
            .filter((scene) => scene.status !== "READY")
            .map((scene) => (
              <div className="scene-status" key={scene.id}>
                <span className="scene-status-id">{scene.id}</span>
                <span className="scene-status-issues">{scene.issues.join(" ") || scene.status}</span>
              </div>
            ))}
        </div>
      )}
    </div>
  );
}
