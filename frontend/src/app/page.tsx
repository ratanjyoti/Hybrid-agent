import { ThemeToggle } from "@/components/shell/theme-toggle";

const APP_NAME = process.env.NEXT_PUBLIC_APP_NAME ?? "Coding Agent";

export default function Home() {
  return (
    <div className="flex min-h-screen">
      <aside className="hidden w-[264px] shrink-0 flex-col border-r bg-sidebar p-3 md:flex">
        <div className="px-2 py-1.5 text-section font-semibold">{APP_NAME}</div>
        <div className="mt-auto">
          <ThemeToggle />
        </div>
      </aside>
      <main className="flex flex-1 flex-col items-center justify-center gap-4 p-6">
        <h1 className="text-greeting font-semibold">What do you want to build?</h1>
        <p className="text-text-muted">The app shell is running. Features arrive milestone by milestone.</p>
        <div className="md:hidden">
          <ThemeToggle />
        </div>
      </main>
    </div>
  );
}
