import type { Metadata } from "next";
import Link from "next/link";

import { ActionForm } from "@/components/action-form";
import { IndexingFields } from "@/components/indexing-fields";
import { Card, formatDate, Input, Label, Select } from "@/components/ui";
import { api, expectOk } from "@/lib/api";
import { versionCursor } from "@/lib/validate";

import {
  deleteKnowledgeBase,
  publishIndexingProfile,
  replaceRetrievalConfig,
  updateKnowledgeBase,
} from "../../actions";
import { knowledgeBase } from "../knowledge-base";

export const metadata: Metadata = { title: "Knowledge base settings" };

export default async function Settings({
  params,
  searchParams,
}: {
  params: Promise<{ workspaceId: string; kbId: string }>;
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const { workspaceId, kbId } = await params;
  const kb = await knowledgeBase(workspaceId, kbId);
  const after = versionCursor((await searchParams).after);
  const path = { workspace_id: kb.workspace_id, kb_id: kb.id };
  const client = await api();
  const [retrieval, indexing, history] = await Promise.all([
    client
      .GET("/v1/workspaces/{workspace_id}/knowledge-bases/{kb_id}/retrieval-config", {
        params: { path },
      })
      .then(expectOk),
    client
      .GET("/v1/workspaces/{workspace_id}/knowledge-bases/{kb_id}/indexing-config", {
        params: { path },
      })
      .then(expectOk),
    client
      .GET("/v1/workspaces/{workspace_id}/knowledge-bases/{kb_id}/indexing-profiles", {
        params: { path, query: { limit: 20, after } },
      })
      .then(expectOk),
  ]);
  const base = `/workspaces/${kb.workspace_id}/knowledge-bases/${kb.id}/settings`;
  const scope = (
    <>
      <input type="hidden" name="workspace_id" value={kb.workspace_id} />
      <input type="hidden" name="kb_id" value={kb.id} />
    </>
  );
  return (
    <div className="grid gap-6">
      <Card title="Details">
        <ActionForm action={updateKnowledgeBase} submit="Save" className="grid gap-3 sm:grid-cols-2">
          {scope}
          <Label>
            Name
            <Input name="name" required maxLength={120} defaultValue={kb.name} />
          </Label>
          <Label>
            Description
            <Input name="description" maxLength={1000} defaultValue={kb.description ?? ""} />
          </Label>
        </ActionForm>
      </Card>

      <Card title="Retrieval">
        <ActionForm action={replaceRetrievalConfig} submit="Save retrieval settings">
          {scope}
          <Label>
            Results (top_k)
            <Input name="top_k" type="number" required min={1} max={100} defaultValue={retrieval.top_k} />
          </Label>
          <Label>
            Strategy
            <Select name="strategy" defaultValue={retrieval.strategy}>
              <option value="dense">Dense (embeddings)</option>
              <option value="lexical">Lexical (full text)</option>
              <option value="hybrid">Hybrid (fused)</option>
            </Select>
          </Label>
          <Label>
            Ranking
            <Select name="ranking_mode" defaultValue={retrieval.ranking_mode}>
              <option value="dense">Strategy order</option>
              <option value="reranked">Cross-encoder rerank</option>
            </Select>
          </Label>
          <Label>
            Query rewrite
            <Select name="query_rewrite" defaultValue={retrieval.query_rewrite}>
              <option value="none">None</option>
              <option value="ollama">Configured rewriter</option>
            </Select>
          </Label>
        </ActionForm>
        <p className="mt-3 text-xs text-zinc-500">
          Reranking and query rewriting need the matching provider on the API. Requests
          can still override these defaults.
        </p>
      </Card>

      <Card title={`Indexing profile (version ${indexing.version})`}>
        <p className="mb-4 text-sm text-zinc-600">
          Publishing creates a new immutable version. Existing documents keep their
          current chunks until you reindex them, and retrieval only mixes chunks from
          compatible embeddings.
        </p>
        <ActionForm
          action={publishIndexingProfile}
          submit="Publish new version"
          pending="Publishing…"
          className="grid gap-4"
          confirm="Publish a new indexing profile? Documents need reindexing to use it."
        >
          {scope}
          <input type="hidden" name="expected_version" value={indexing.version} />
          <IndexingFields initial={indexing.config} />
        </ActionForm>
      </Card>

      <Card title="Profile history (oldest first)">
        <table className="w-full text-left text-sm">
          <thead className="text-zinc-500">
            <tr>
              <th className="py-2 font-medium">Version</th>
              <th className="py-2 font-medium">Model</th>
              <th className="py-2 font-medium">Chunks</th>
              <th className="py-2 font-medium">Published</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-zinc-100">
            {history.items.map((profile) => (
              <tr key={profile.version}>
                <td className="py-2">{profile.version}</td>
                <td className="py-2">
                  {profile.config.embedding_model_id} ({profile.config.embedding_dimensions}d)
                </td>
                <td className="py-2">
                  {profile.config.chunk_size} / {profile.config.chunk_overlap} {profile.config.chunk_unit}
                </td>
                <td className="py-2">{formatDate(profile.created_at)}</td>
              </tr>
            ))}
          </tbody>
        </table>
        {after || history.next_cursor ? (
          <nav className="mt-4 flex gap-4 text-sm">
            {after ? <Link href={base} className="underline">First page</Link> : null}
            {history.next_cursor ? (
              <Link href={`${base}?after=${history.next_cursor}`} className="underline">
                Next page
              </Link>
            ) : null}
          </nav>
        ) : null}
      </Card>

      <Card title="Delete">
        <ActionForm
          action={deleteKnowledgeBase}
          submit="Delete knowledge base"
          variant="danger"
          pending="Deleting…"
          confirm={`Delete ${kb.name}? This cannot be undone.`}
        >
          {scope}
          <p className="text-sm text-zinc-600">Only empty knowledge bases can be deleted.</p>
        </ActionForm>
      </Card>
    </div>
  );
}
