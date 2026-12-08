import { Boxes } from "lucide-react";
import type { Metadata } from "next";

import { PlaceholderPage } from "@/components/common/placeholder-page";

export const metadata: Metadata = { title: "Models" };

export default function Page() {
  return <PlaceholderPage title="Models" icon={Boxes} description="The model table, endpoint health, connection tests and routing settings arrive with milestone M8." />;
}
