import Link from "next/link";
import type { ReactNode } from "react";

import { NavLink } from "@/components/nav-link";

import { workspace } from "./workspace";

export default async function WorkspaceLayout({
  children,
  params,
}: {
  children: ReactNode;
  params: Promise<{ workspaceId: string }>;
}) {
  const { workspaceId } = await params;
  const current = await workspace(workspaceId);
  const base = `/workspaces/${current.id}`;
  return (
    <>
      <nav className="mb-2 text-sm text-zinc-600">
        <Link href="/workspaces" className="hover:underline">Workspaces</Link> /
      </nav>
      <h1 className="text-2xl font-semibold tracking-tight">{current.name}</h1>
      <nav className="mb-6 mt-4 flex gap-4 border-b border-zinc-200 text-sm">
        <NavLink href={base} exact>
          Overview
        </NavLink>
        <NavLink href={`${base}/knowledge-bases`}>Knowledge bases</NavLink>
        <NavLink href={`${base}/members`}>Members</NavLink>
        <NavLink href={`${base}/service-accounts`}>Service accounts</NavLink>
      </nav>
      {children}
    </>
  );
}
