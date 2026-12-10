"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useState } from "react";

import { AssetThumb } from "@/components/AssetThumb";
import { Notice } from "@/components/Notice";
import { ProjectNav } from "@/components/ProjectNav";
import { Shell } from "@/components/Shell";
import { api, ApiError, mediaUrl } from "@/lib/api";
import { formatBytes, formatDate, formatDateOnly } from "@/lib/format";
import type { Asset, Project } from "@/lib/types";

type Filter = "ALL" | "USED" | "UNUSED";

const FILTERS: Array<{ value: Filter; label: string }> = [
  { value: "ALL", label: "All" },
  { value: "USED", label: "In use" },
  { value: "UNUSED", label: "Unused" },
];

function isUsed(asset: Asset): boolean {
  return asset.used_by_scene_ids.length > 0;
}

export default function AssetsPage() {
  const { id } = useParams<{ id: string }>();
  const [project, setProject] = useState<Project | null>(null);
  const [assets, setAssets] = useState<Asset[] | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState<Filter>("ALL");
  const [uploading, setUploading] = useState(false);
  const [deleting, setDeleting] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [nextProject, nextAssets] = await Promise.all([api.getProject(id), api.listAssets(id)]);
      setProject(nextProject);
      setAssets(nextAssets);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to load the asset library.");
    } finally {
      setLoading(false);
    }
  }, [id]);

  useEffect(() => {
    void load();
  }, [load]);

  const visible = useMemo(() => {
    if (!assets) return [];
    const query = search.trim().toLowerCase();
    return assets.filter((asset) => {
      if (filter === "USED" && !isUsed(asset)) return false;
      if (filter === "UNUSED" && isUsed(asset)) return false;
      if (!query) return true;
      return (
        asset.original_name.toLowerCase().includes(query) ||
        asset.filename.toLowerCase().includes(query)
      );
    });
  }, [assets, filter, search]);

  const usedCount = assets?.filter(isUsed).length ?? 0;
  const missingCount = assets?.filter((asset) => asset.missing).length ?? 0;

  async function onUpload(event: React.ChangeEvent<HTMLInputElement>) {
    const files = Array.from(event.target.files ?? []);
    event.target.value = "";
    if (files.length === 0 || uploading) return;
    setUploading(true);
    setError(null);
    try {
      for (const file of files) {
        await api.uploadAsset(id, file);
      }
      setNotice(files.length === 1 ? `Uploaded ${files[0].name}.` : `Uploaded ${files.length} files.`);
      setAssets(await api.listAssets(id));
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to upload the image.");
    } finally {
      setUploading(false);
    }
  }

  async function onDelete(asset: Asset) {
    if (deleting) return;
    if (!window.confirm(`Delete "${asset.original_name}"? This removes the file permanently.`)) return;
    setDeleting(asset.filename);
    setError(null);
    try {
      await api.deleteAsset(id, asset.filename);
      setAssets((current) => (current ? current.filter((item) => item.id !== asset.id) : current));
      setNotice(`Deleted ${asset.original_name}.`);
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        setError("This asset is in use and cannot be deleted. Unassign it from its scenes first.");
      } else {
        setError(err instanceof ApiError ? err.message : "Failed to delete the asset.");
      }
    } finally {
      setDeleting(null);
    }
  }

  return (
    <Shell>
      <div className="breadcrumb">
        <Link href="/">Projects</Link> / <Link href={`/projects/${id}`}>{project?.name ?? "Project"}</Link> / Assets
      </div>
      <div className="page-head">
        <div>
          <h1>Assets</h1>
          <p className="page-sub">
            {assets
              ? `${assets.length} ${assets.length === 1 ? "asset" : "assets"} · ${usedCount} in use${
                  missingCount ? ` · ${missingCount} missing on disk` : ""
                }`
              : "Images available to this project"}
          </p>
        </div>
        <div className="row-actions">
          <label className="btn btn-primary btn-sm upload-button">
            {uploading ? "Uploading…" : "Upload image"}
            <input
              type="file"
              accept="image/png,image/jpeg,image/webp"
              multiple
              onChange={onUpload}
              disabled={uploading}
              className="visually-hidden"
              aria-label="Upload image"
            />
          </label>
        </div>
      </div>
      <ProjectNav projectId={id} />

      {notice && <Notice message={notice} onDismiss={() => setNotice(null)} />}
      {error && (
        <div className="error-banner" role="alert">
          <span>{error}</span>
          <button className="btn btn-sm btn-ghost" onClick={() => void load()}>
            Retry
          </button>
        </div>
      )}

      {loading && !assets && <div className="loading">Loading assets…</div>}

      {assets && assets.length > 0 && (
        <div className="asset-toolbar">
          <input
            className="input"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            placeholder="Search by file name"
            aria-label="Search assets"
          />
          <div className="toolbar" role="group" aria-label="Filter assets">
            {FILTERS.map((option) => (
              <button
                key={option.value}
                className="btn btn-sm btn-filter"
                aria-pressed={filter === option.value}
                onClick={() => setFilter(option.value)}
              >
                {option.label}
              </button>
            ))}
          </div>
        </div>
      )}

      {assets && assets.length === 0 && (
        <div className="list">
          <div className="empty">
            <div className="empty-title">No assets yet</div>
            <p>Upload a PNG, JPEG or WEBP image to reuse it across storyboard scenes.</p>
            <p style={{ marginTop: 16 }}>
              <label className="btn btn-sm upload-button">
                Upload the first image
                <input
                  type="file"
                  accept="image/png,image/jpeg,image/webp"
                  onChange={onUpload}
                  disabled={uploading}
                  className="visually-hidden"
                  aria-label="Upload the first image"
                />
              </label>
            </p>
          </div>
        </div>
      )}

      {assets && assets.length > 0 && visible.length === 0 && (
        <div className="list">
          <div className="empty">
            <div className="empty-title">No matching assets</div>
            <p>Try a different search or filter.</p>
          </div>
        </div>
      )}

      {visible.length > 0 && (
        <div className="asset-grid">
          {visible.map((asset) => (
            <article className="asset-card" key={asset.id}>
              {asset.missing ? (
                <div className="asset-thumb asset-thumb-empty">Missing on disk</div>
              ) : (
                <a
                  className="asset-thumb-link"
                  href={mediaUrl(asset.media_ref)}
                  target="_blank"
                  rel="noreferrer"
                  title={`Open ${asset.original_name}`}
                >
                  <AssetThumb projectId={id} filename={asset.filename} alt={asset.original_name} />
                </a>
              )}
              <div className="asset-body">
                <div className="asset-name" title={asset.original_name}>
                  {asset.original_name}
                </div>
                <div className="asset-meta">
                  {asset.width}×{asset.height} · {formatBytes(asset.size_bytes)} · {asset.format}
                </div>
                <div className="asset-meta" title={formatDate(asset.created_at)}>
                  Added {formatDateOnly(asset.created_at)}
                </div>
                <div className="asset-usage">
                  {isUsed(asset) ? (
                    <span className="chip chip-running">
                      {asset.used_by_scene_ids.length} scene
                      {asset.used_by_scene_ids.length === 1 ? "" : "s"}
                    </span>
                  ) : (
                    <span className="chip">Unused</span>
                  )}
                  {asset.missing && <span className="chip chip-failed">Missing file</span>}
                </div>
                {isUsed(asset) && (
                  <div className="asset-used-by" title={asset.used_by_scene_ids.join(", ")}>
                    {asset.used_by_scene_ids.join(", ")}
                  </div>
                )}
                <div className="asset-actions">
                  <Link className="btn btn-sm" href={`/projects/${id}/storyboard`}>
                    Assign
                  </Link>
                  <button
                    className="btn btn-sm btn-ghost btn-danger"
                    onClick={() => void onDelete(asset)}
                    disabled={deleting === asset.filename || isUsed(asset)}
                    title={isUsed(asset) ? "Unassign this asset from its scenes first" : undefined}
                  >
                    {deleting === asset.filename ? "Deleting…" : "Delete"}
                  </button>
                </div>
              </div>
            </article>
          ))}
        </div>
      )}
    </Shell>
  );
}
