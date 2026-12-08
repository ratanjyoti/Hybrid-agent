import { Skeleton } from "@/components/ui/skeleton";

/** Loading skeletons in the final layout shape (plan 7.7). */
export function ListSkeleton({ rows = 5 }: { rows?: number }) {
  return (
    <div className="space-y-2" aria-hidden>
      {Array.from({ length: rows }, (_, i) => (
        <Skeleton key={i} className="h-7 w-full" style={{ opacity: 1 - i * 0.12 }} />
      ))}
    </div>
  );
}

export function TranscriptSkeleton() {
  return (
    <div className="space-y-6" aria-busy="true" aria-label="Loading the conversation">
      <Skeleton className="ml-auto h-12 w-3/5 rounded-xl" />
      <div className="space-y-2">
        <Skeleton className="h-4 w-32" />
        <Skeleton className="h-4 w-full" />
        <Skeleton className="h-4 w-4/5" />
      </div>
      <Skeleton className="h-9 w-2/3" />
      <Skeleton className="h-28 w-full rounded-xl" />
    </div>
  );
}

export function TableSkeleton({ rows = 4 }: { rows?: number }) {
  return (
    <div className="space-y-px overflow-hidden rounded-xl border" aria-hidden>
      <Skeleton className="h-10 w-full rounded-none" />
      {Array.from({ length: rows }, (_, i) => (
        <Skeleton key={i} className="h-12 w-full rounded-none opacity-70" />
      ))}
    </div>
  );
}
