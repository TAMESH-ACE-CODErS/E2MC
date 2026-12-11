"use client";

import Link from "next/link";
import { useParams } from "next/navigation";

import { ProjectNav } from "@/components/ProjectNav";
import { Shell } from "@/components/Shell";
import { SourceVideos } from "@/components/SourceVideos";

const WORKFLOW_STEPS = [
  { title: "Source footage", detail: "Upload a video you own or are authorized to process." },
  { title: "Analysis", detail: "Transcript and scenes are extracted automatically." },
  { title: "Highlights", detail: "Promising moments are ranked for your review." },
  { title: "Clips", detail: "Generate MP4 clips from the moments you select." },
  { title: "Quality & review", detail: "Check results, then approve or reject each clip." },
];

export default function CreatorStudioPage() {
  const { id } = useParams<{ id: string }>();

  return (
    <Shell>
      <div className="breadcrumb">
        <Link href="/">Projects</Link> / <Link href={`/projects/${id}`}>Project</Link> / Creator
        Studio
      </div>
      <div className="page-head">
        <div>
          <h1>Creator Studio</h1>
          <p className="page-sub">
            Turn source footage into reviewed clips — upload, analyze, pick moments,
            generate, check quality, approve.
          </p>
        </div>
        <div className="row-actions">
          <Link className="btn btn-sm" href={`/projects/${id}/automations`}>
            Automation profiles
          </Link>
        </div>
      </div>
      <ProjectNav projectId={id} />

      <ol className="workflow-steps" aria-label="Creator workflow">
        {WORKFLOW_STEPS.map((step, index) => (
          <li key={step.title} className="workflow-step">
            <span className="workflow-step-no" aria-hidden="true">
              {index + 1}
            </span>
            <span className="workflow-step-text">
              <span className="workflow-step-title">{step.title}</span>
              <span className="workflow-step-detail">{step.detail}</span>
            </span>
          </li>
        ))}
      </ol>

      <SourceVideos projectId={id} />
    </Shell>
  );
}
