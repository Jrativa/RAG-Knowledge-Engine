import "server-only";

import { api, expectOk } from "@/lib/api";

type Path = { workspace_id: string; kb_id: string };

const PAGE = 100;
const MAX_PAGES = 10;

/** Every page of an array-returning list, up to a bound, following the last ID. */
async function collect<T extends { id: string }>(
  read: (after: string | undefined) => Promise<T[]>,
): Promise<T[]> {
  const items: T[] = [];
  let after: string | undefined;
  for (let page = 0; page < MAX_PAGES; page += 1) {
    const batch = await read(after);
    items.push(...batch);
    if (batch.length < PAGE) break;
    after = batch.at(-1)?.id;
  }
  return items;
}

export async function datasets(path: Path) {
  const client = await api();
  return collect(async (after) =>
    expectOk(
      await client.GET("/v1/workspaces/{workspace_id}/knowledge-bases/{kb_id}/evaluation-datasets", {
        params: { path, query: { limit: PAGE, after } },
      }),
    ),
  );
}

export async function reports(path: Path) {
  const client = await api();
  return collect(async (after) =>
    expectOk(
      await client.GET("/v1/workspaces/{workspace_id}/knowledge-bases/{kb_id}/evaluations", {
        params: { path, query: { limit: PAGE, after } },
      }),
    ),
  );
}

export async function evaluationRuns(path: Path) {
  const client = await api();
  return collect(async (after) =>
    expectOk(
      await client.GET("/v1/workspaces/{workspace_id}/knowledge-bases/{kb_id}/evaluation-runs", {
        params: { path, query: { limit: PAGE, after } },
      }),
    ),
  );
}

/** Ready documents, which are the only ones a dataset can include. */
export async function readyDocuments(path: Path) {
  const client = await api();
  const page = await expectOk(
    await client.GET("/v1/workspaces/{workspace_id}/knowledge-bases/{kb_id}/documents", {
      params: { path, query: { limit: 100 } },
    }),
  );
  return page.items.filter((doc) => doc.state === "ready");
}
