import { BarChart3 } from "lucide-react";
import type { Metadata } from "next";

import { PlaceholderPage } from "@/components/common/placeholder-page";

export const metadata: Metadata = { title: "Usage" };

export default function Page() {
  return <PlaceholderPage title="Usage" icon={BarChart3} description="Spend, cost per resolved task, estimated saving against frontier-only, and charts by model and session arrive with milestone M8." />;
}
