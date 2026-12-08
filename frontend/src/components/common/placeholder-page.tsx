import type { LucideIcon } from "lucide-react";
import type { ReactNode } from "react";

import { EmptyState } from "./empty-state";

/** A page whose content arrives in a later milestone (plan 16). */
export function PlaceholderPage({
  title,
  icon,
  description,
  children,
}: {
  title: string;
  icon: LucideIcon;
  description: string;
  children?: ReactNode;
}) {
  return (
    <div className="flex-1 overflow-y-auto">
      <div className="mx-auto w-full max-w-[1100px] space-y-6 px-4 py-6 min-[900px]:px-6">
        <h1 className="text-title font-semibold">{title}</h1>
        {children}
        <div className="rounded-2xl border bg-surface">
          <EmptyState icon={icon} title={`${title} is coming soon`} description={description} />
        </div>
      </div>
    </div>
  );
}
