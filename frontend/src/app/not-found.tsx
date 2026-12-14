import { FileQuestion } from "lucide-react";
import Link from "next/link";

import { EmptyState } from "@/components/common/empty-state";
import { Button } from "@/components/ui/button";

/** Any address that matches no route: the app's look and theme, and a way back (QA 2026-12-14). */
export default function NotFound() {
  return (
    <main className="flex min-h-dvh items-center justify-center bg-background p-4">
      <EmptyState
        icon={FileQuestion}
        title="This page does not exist"
        description="The address may be mistyped, or the page has moved."
        action={
          <Button asChild>
            <Link href="/">Go to Home</Link>
          </Button>
        }
      />
    </main>
  );
}
