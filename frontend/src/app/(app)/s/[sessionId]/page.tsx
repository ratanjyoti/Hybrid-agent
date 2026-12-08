"use client";

import { useParams } from "next/navigation";

import { SessionWorkspace } from "@/components/session/workspace";

export default function Page() {
  const { sessionId } = useParams<{ sessionId: string }>();
  return <SessionWorkspace key={sessionId} sessionId={sessionId} />;
}
