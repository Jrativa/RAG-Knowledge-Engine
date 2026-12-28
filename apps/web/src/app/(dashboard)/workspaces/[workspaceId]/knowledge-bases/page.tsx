import type { Metadata } from "next";
import Link from "next/link";

import { ActionForm } from "@/components/action-form";
import { IndexingFields } from "@/components/indexing-fields";
import { Card, Input, Label } from "@/components/ui";
import { api, expectOk } from "@/lib/api";
import { LOCAL_PROFILE } from "@/lib/presets";
import { cursor } from "@/lib/validate";

import { workspace } from "../workspace";
import { createKnowledgeBase } from "./actions";

export const metadata: Metadata = { title: "Knowledge bases" };

export default async function KnowledgeBases({
  params,
  searchParams,
}: {
  params: Promise<{ workspaceId: string }>;
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const current = await workspace((await params).workspaceId);
  const after = cursor((await searchParams).after);
  const page = await expectOk(
    await (await api()).GET("/v1/workspaces/{workspace_id}/knowledge-bases", {
      params: { path: { workspace_id: current.id }, query: { limit: 50, after } },
    }),
  );
  const base = `/workspaces/${current.id}/knowledge-bases`;
  return (
    <div className="grid gap-6">
      <Card>
        {page.items.length === 0 ? (
          <p className="text-sm text-zinc-600">This workspace has no knowledge bases yet.</p>
        ) : (
          <ul className="divide-y divide-zinc-100">
            {page.items.map((kb) => (
              <li key={kb.id} className="flex items-center justify-between gap-4 py-3">
                <div>
                  <Link href={`${base}/${kb.id}`} className="font-medium hover:underline">
                    {kb.name}
                  </Link>
                  {kb.description ? (
                    <p className="text-sm text-zinc-600">{kb.description}</p>
                  ) : null}
                </div>
                <span className="shrink-0 text-xs text-zinc-500">
                  Indexing v{kb.current_indexing_version}
                </span>
              </li>
            ))}
          </ul>
        )}
        {after || page.next_cursor ? (
          <nav className="mt-4 flex gap-4 text-sm">
            {after ? <Link href={base} className="underline">First page</Link> : null}
            {page.next_cursor ? (
              <Link href={`${base}?after=${page.next_cursor}`} className="underline">
                Next page
              </Link>
            ) : null}
          </nav>
        ) : null}
      </Card>
      <Card title="Create a knowledge base">
        <ActionForm
          action={createKnowledgeBase}
          submit="Create"
          pending="Creating…"
          className="grid gap-4"
        >
          <input type="hidden" name="workspace_id" value={current.id} />
          <div className="grid gap-3 sm:grid-cols-2">
            <Label>
              Name
              <Input name="name" required maxLength={120} />
            </Label>
            <Label>
              Results per query (top_k)
              <Input name="top_k" type="number" required min={1} max={100} defaultValue={10} />
            </Label>
            <Label className="sm:col-span-2">
              Description
              <Input name="description" maxLength={1000} />
            </Label>
          </div>
          <IndexingFields initial={LOCAL_PROFILE} />
        </ActionForm>
      </Card>
    </div>
  );
}
