"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";

import { AssetThumb } from "@/components/AssetThumb";
import { api, ApiError } from "@/lib/api";
import type { Asset } from "@/lib/types";
import { formatBytes } from "@/lib/format";

interface AssetPickerProps {
  projectId: string;
  selectedFilename?: string;
  onSelect: (asset: Asset) => void;
  onClose: () => void;
}

export function AssetPicker({ projectId, selectedFilename, onSelect, onClose }: AssetPickerProps) {
  const [assets, setAssets] = useState<Asset[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [search, setSearch] = useState("");

  const load = useCallback(async () => {
    setError(null);
    try {
      setAssets(await api.listAssets(projectId));
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to load the asset library.");
    }
  }, [projectId]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    const handler = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [onClose]);

  const visible = useMemo(() => {
    const query = search.trim().toLowerCase();
    if (!assets) return [];
    if (!query) return assets;
    return assets.filter(
      (asset) =>
        asset.original_name.toLowerCase().includes(query) ||
        asset.filename.toLowerCase().includes(query),
    );
  }, [assets, search]);

  return (
    <section className="picker" aria-label="Choose an image from the asset library">
      <div className="picker-head">
        <div>
          <h3>Asset library</h3>
          <p className="field-hint">Pick an uploaded image to reuse it in this scene.</p>
        </div>
        <button className="btn btn-sm btn-ghost" onClick={onClose}>
          Close
        </button>
      </div>

      <input
        className="input"
        value={search}
        onChange={(event) => setSearch(event.target.value)}
        placeholder="Search by file name"
        aria-label="Search assets"
      />

      {error && (
        <div className="error-banner" role="alert" style={{ marginTop: 12, marginBottom: 0 }}>
          <span>{error}</span>
          <button className="btn btn-sm btn-ghost" onClick={() => void load()}>
            Retry
          </button>
        </div>
      )}

      {assets === null && !error && <p className="loading">Loading assets…</p>}

      {assets !== null && assets.length === 0 && (
        <div className="empty picker-empty">
          <div className="empty-title">No assets yet</div>
          <p>
            Upload an image from the <Link href={`/projects/${projectId}/assets`}>Assets page</Link> or the scene
            editor, then choose it here.
          </p>
        </div>
      )}

      {assets !== null && assets.length > 0 && visible.length === 0 && (
        <p className="notice" style={{ marginTop: 12 }}>
          No assets match “{search}”.
        </p>
      )}

      {visible.length > 0 && (
        <div className="picker-grid">
          {visible.map((asset) => (
            <button
              key={asset.id}
              type="button"
              className={
                asset.filename === selectedFilename ? "picker-item picker-item-selected" : "picker-item"
              }
              onClick={() => onSelect(asset)}
              disabled={asset.missing}
              title={asset.missing ? "File is missing on disk" : asset.original_name}
            >
              <AssetThumb
                projectId={projectId}
                filename={asset.filename}
                alt={asset.original_name}
                className="picker-thumb"
              />
              <span className="picker-name">{asset.original_name}</span>
              <span className="picker-meta">
                {asset.width}×{asset.height} · {formatBytes(asset.size_bytes)}
                {asset.missing ? " · missing" : ""}
              </span>
              {asset.filename === selectedFilename && <span className="picker-current">Current</span>}
            </button>
          ))}
        </div>
      )}
    </section>
  );
}
