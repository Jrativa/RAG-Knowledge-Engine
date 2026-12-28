import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";

import { AutoRefresh } from "@/components/auto-refresh";
import { Card, formatDate, Mono } from "@/components/ui";
import { api, expectOk } from "@/lib/api";

import { knowledgeBase } from "../../knowledge-base";
import { StateBadge } from "../../state-badge";

export const metadata: Metadata = { title: "Ingestion job" };

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** Error codes the worker records, explained without document contents. */
const ERRORS: Record<string, string> = {
  invalid_source:
    "The file could not be read: it may be encrypted, image-only, empty, or not valid UTF-8.",
  processing_failed: "Indexing failed after retries. Check the worker and try reindexing.",
};

export default async function Job({
  params,
}: {
  params: Promise<{ workspaceId: string; kbId: string; jobId: string }>;
}) {
  const { workspaceId, kbId, jobId } = await params;
  if (!UUID.test(jobId)) {
    notFound();
  }
  const kb = await knowledgeBase(workspaceId, kbId);
  const job = await expectOk(
    await (await api()).GET("/v1/workspaces/{workspace_id}/knowledge-bases/{kb_id}/jobs/{job_id}", {
      params: { path: { workspace_id: kb.workspace_id, kb_id: kb.id, job_id: jobId } },
    }),
  );
  const rows: [string, React.ReactNode][] = [
    ["Status", <StateBadge key="status" state={job.status} />],
    ["Document", <Mono key="document">{job.document_id}</Mono>],
    ["Indexing version", job.indexing_version],
    ["Attempts", job.attempts],
    ["Created", formatDate(job.created_at)],
    ["Updated", formatDate(job.updated_at)],
  ];
  if (job.error_code) {
    rows.push(["Error", `${job.error_code}. ${ERRORS[job.error_code] ?? ""}`.trim()]);
  }
  return (
    <Card title="Ingestion job">
      <AutoRefresh active={job.status === "queued" || job.status === "running"} />
      <dl className="grid grid-cols-[9rem_1fr] gap-y-2 text-sm">
        {rows.map(([label, value]) => (
          <div key={label} className="contents">
            <dt className="text-zinc-500">{label}</dt>
            <dd>{value}</dd>
          </div>
        ))}
      </dl>
      <Link href={`/workspaces/${kb.workspace_id}/knowledge-bases/${kb.id}`} className="mt-4 inline-block text-sm underline">
        Back to documents
      </Link>
    </Card>
  );
}
