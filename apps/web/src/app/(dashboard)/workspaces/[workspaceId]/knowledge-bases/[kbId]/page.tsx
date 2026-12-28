import type { Metadata } from "next";
import Link from "next/link";

import { ActionForm } from "@/components/action-form";
import { AutoRefresh } from "@/components/auto-refresh";
import { Card, formatDate, Input, Label } from "@/components/ui";
import { api, expectOk } from "@/lib/api";
import { cursor } from "@/lib/validate";

import { deleteDocument, reindexDocument, uploadDocument } from "../actions";
import { knowledgeBase } from "./knowledge-base";
import { StateBadge } from "./state-badge";

export const metadata: Metadata = { title: "Documents" };

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MiB`;
}

export default async function Documents({
  params,
  searchParams,
}: {
  params: Promise<{ workspaceId: string; kbId: string }>;
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const { workspaceId, kbId } = await params;
  const kb = await knowledgeBase(workspaceId, kbId);
  const after = cursor((await searchParams).after);
  const path = { workspace_id: kb.workspace_id, kb_id: kb.id };
  const page = await expectOk(
    await (await api()).GET("/v1/workspaces/{workspace_id}/knowledge-bases/{kb_id}/documents", {
      params: { path, query: { limit: 50, after } },
    }),
  );
  const base = `/workspaces/${kb.workspace_id}/knowledge-bases/${kb.id}`;
  const pending = page.items.some((doc) => doc.state === "queued" || doc.state === "processing");
  const scope = (
    <>
      <input type="hidden" name="workspace_id" value={kb.workspace_id} />
      <input type="hidden" name="kb_id" value={kb.id} />
    </>
  );
  return (
    <div className="grid gap-6">
      <AutoRefresh active={pending} />
      <Card title="Upload a document">
        <ActionForm action={uploadDocument} submit="Upload" pending="Uploading…">
          {scope}
          {/* A new key per render: retrying a failed submission reuses it. */}
          <input type="hidden" name="idempotency_key" value={crypto.randomUUID()} />
          <Label>
            PDF or TXT, up to 10 MiB
            <Input name="file" type="file" required accept=".pdf,.txt,application/pdf,text/plain" />
          </Label>
        </ActionForm>
      </Card>
      <Card title="Documents">
        {page.items.length === 0 ? (
          <p className="text-sm text-zinc-600">No documents yet.</p>
        ) : (
          <table className="w-full text-left text-sm">
            <thead className="text-zinc-500">
              <tr>
                <th className="py-2 font-medium">File</th>
                <th className="py-2 font-medium">State</th>
                <th className="py-2 font-medium">Size</th>
                <th className="py-2 font-medium">Updated</th>
                <th className="py-2 font-medium">
                  <span className="sr-only">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-100">
              {page.items.map((doc) => (
                <tr key={doc.id}>
                  <td className="py-2 font-medium">{doc.filename}</td>
                  <td className="py-2">
                    <StateBadge state={doc.state} />
                  </td>
                  <td className="py-2">{formatBytes(doc.byte_size)}</td>
                  <td className="py-2">{formatDate(doc.updated_at)}</td>
                  <td className="flex justify-end gap-2 py-2">
                    <ActionForm action={reindexDocument} submit="Reindex" variant="secondary" pending="Queuing…">
                      {scope}
                      <input type="hidden" name="document_id" value={doc.id} />
                      <input type="hidden" name="idempotency_key" value={crypto.randomUUID()} />
                    </ActionForm>
                    <ActionForm
                      action={deleteDocument}
                      submit="Delete"
                      variant="danger"
                      pending="Deleting…"
                      confirm={`Delete ${doc.filename}? Its chunks stop being retrievable immediately.`}
                    >
                      {scope}
                      <input type="hidden" name="document_id" value={doc.id} />
                    </ActionForm>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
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
        {pending ? (
          <p className="mt-4 text-xs text-zinc-500" role="status">
            Indexing in progress. This page refreshes automatically.
          </p>
        ) : null}
      </Card>
    </div>
  );
}
