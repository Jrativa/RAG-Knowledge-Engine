import "server-only";

import { notFound } from "next/navigation";
import { cache } from "react";

import { api, expectOk } from "@/lib/api";

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** The knowledge base for a route segment, read once per request. */
export const knowledgeBase = cache(async (workspaceId: string, kbId: string) => {
  if (!UUID.test(workspaceId) || !UUID.test(kbId)) {
    notFound();
  }
  return expectOk(
    await (await api()).GET("/v1/workspaces/{workspace_id}/knowledge-bases/{kb_id}", {
      params: { path: { workspace_id: workspaceId, kb_id: kbId } },
    }),
  );
});
