import "server-only";

import { notFound } from "next/navigation";
import { cache } from "react";

import { api, expectOk } from "@/lib/api";

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** The workspace for a route segment, read once per request. */
export const workspace = cache(async (id: string) => {
  if (!UUID.test(id)) {
    notFound();
  }
  return expectOk(
    await (await api()).GET("/v1/workspaces/{workspace_id}", {
      params: { path: { workspace_id: id } },
    }),
  );
});
