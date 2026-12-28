import type { Metadata } from "next";

import { api, expectOk } from "@/lib/api";

import { knowledgeBase } from "../knowledge-base";
import { SearchComparison } from "./search-comparison";

export const metadata: Metadata = { title: "Search" };

export default async function Search({
  params,
}: {
  params: Promise<{ workspaceId: string; kbId: string }>;
}) {
  const { workspaceId, kbId } = await params;
  const kb = await knowledgeBase(workspaceId, kbId);
  const defaults = await expectOk(
    await (await api()).GET("/v1/workspaces/{workspace_id}/knowledge-bases/{kb_id}/retrieval-config", {
      params: { path: { workspace_id: kb.workspace_id, kb_id: kb.id } },
    }),
  );
  return (
    <>
      <p className="mb-4 text-sm text-zinc-600">
        Try a query against the indexed documents, and compare two retrieval settings
        side by side. Searches are not saved.
      </p>
      <SearchComparison
        workspaceId={kb.workspace_id}
        kbId={kb.id}
        defaults={{
          top_k: defaults.top_k,
          strategy: defaults.strategy ?? "dense",
          ranking_mode: defaults.ranking_mode ?? "dense",
          query_rewrite: defaults.query_rewrite ?? "none",
        }}
      />
    </>
  );
}
