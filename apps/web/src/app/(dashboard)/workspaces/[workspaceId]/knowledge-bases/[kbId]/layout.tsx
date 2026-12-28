import type { ReactNode } from "react";

import { NavLink } from "@/components/nav-link";

import { knowledgeBase } from "./knowledge-base";

export default async function KnowledgeBaseLayout({
  children,
  params,
}: {
  children: ReactNode;
  params: Promise<{ workspaceId: string; kbId: string }>;
}) {
  const { workspaceId, kbId } = await params;
  const kb = await knowledgeBase(workspaceId, kbId);
  const base = `/workspaces/${kb.workspace_id}/knowledge-bases/${kb.id}`;
  return (
    <>
      <h2 className="text-xl font-semibold">{kb.name}</h2>
      {kb.description ? <p className="mt-1 text-sm text-zinc-600">{kb.description}</p> : null}
      <nav className="mb-6 mt-4 flex gap-4 border-b border-zinc-200 text-sm">
        <NavLink href={base} exact>
          Documents
        </NavLink>
        <NavLink href={`${base}/search`}>Search</NavLink>
        <NavLink href={`${base}/evaluations`}>Evaluations</NavLink>
        <NavLink href={`${base}/settings`}>Settings</NavLink>
      </nav>
      {children}
    </>
  );
}
