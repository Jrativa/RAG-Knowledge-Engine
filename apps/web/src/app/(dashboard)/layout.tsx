import Link from "next/link";
import type { ReactNode } from "react";

import { Mono } from "@/components/ui";
import { currentUser } from "@/lib/me";

export default async function DashboardLayout({ children }: { children: ReactNode }) {
  const me = await currentUser();
  return (
    <div className="min-h-screen">
      <header className="border-b border-zinc-200 bg-white">
        <div className="mx-auto flex max-w-5xl items-center justify-between px-6 py-3">
          <Link href="/workspaces" className="font-semibold">
            Knowledge Engine
          </Link>
          <div className="flex items-center gap-4 text-sm">
            <span className="text-right">
              <span className="block">{me.displayName ?? me.email ?? "Signed in"}</span>
              <span title="Your user ID. Share it to be added to a workspace.">
                <Mono>{me.id}</Mono>
              </span>
            </span>
            <form method="post" action="/auth/logout">
              <button type="submit" className="text-zinc-600 underline hover:text-zinc-900">
                Sign out
              </button>
            </form>
          </div>
        </div>
      </header>
      <main className="mx-auto max-w-5xl px-6 py-8">{children}</main>
    </div>
  );
}
