"use client";

import { useParams } from "next/navigation";

import { ProjectSettings } from "@/components/projects/project-settings";

export default function Page() {
  const { projectId } = useParams<{ projectId: string }>();
  return <ProjectSettings projectId={projectId} />;
}
