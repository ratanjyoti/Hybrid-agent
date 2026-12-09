"use client";

import { useParams } from "next/navigation";

import { RunDetail } from "@/components/evals/run-detail";

export default function Page() {
  const { runId } = useParams<{ runId: string }>();
  return <RunDetail key={runId} runId={runId} />;
}
