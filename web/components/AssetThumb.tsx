"use client";

import { useState } from "react";

import { assetThumbnailUrl } from "@/lib/api";

export function AssetThumb({
  projectId,
  filename,
  alt,
  className = "asset-thumb",
}: {
  projectId: string;
  filename: string;
  alt: string;
  className?: string;
}) {
  const [failed, setFailed] = useState(false);
  if (failed) {
    return (
      <div className={`${className} asset-thumb-empty`} role="img" aria-label={`${alt} (no preview)`}>
        No preview
      </div>
    );
  }
  // eslint-disable-next-line @next/next/no-img-element
  return (
    <img
      className={className}
      src={assetThumbnailUrl(projectId, filename)}
      alt={alt}
      loading="lazy"
      onError={() => setFailed(true)}
    />
  );
}
