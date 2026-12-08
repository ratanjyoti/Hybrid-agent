import { FlaskConical } from "lucide-react";
import type { Metadata } from "next";

import { PlaceholderPage } from "@/components/common/placeholder-page";

export const metadata: Metadata = { title: "Evals" };

export default function Page() {
  return <PlaceholderPage title="Evals" icon={FlaskConical} description="Evaluation runs with paired comparisons between routing profiles arrive with milestone M9." />;
}
