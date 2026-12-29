import type { Metadata } from "next";
import Link from "next/link";
import { notFound, redirect } from "next/navigation";

import { AutoRefresh } from "@/components/auto-refresh";
import { Badge, Card, formatDate } from "@/components/ui";
import { api, expectOk } from "@/lib/api";
import { runErrorMessage, runPending } from "@/lib/evaluation";

import { knowledgeBase } from "../../../knowledge-base";

export const metadata: Metadata = { title: "Evaluation run" };

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export default async function EvaluationRun({
  params,
}: {
  params: Promise<{ workspaceId: string; kbId: string; runId: string }>;
}) {
  const { workspaceId, kbId, runId } = await params;
  if (!UUID.test(runId)) notFound();
  const kb = await knowledgeBase(workspaceId, kbId);
  const run = await expectOk(
    await (await api()).GET("/v1/workspaces/{workspace_id}/knowledge-bases/{kb_id}/evaluation-runs/{run_id}", {
      params: { path: { workspace_id: kb.workspace_id, kb_id: kb.id, run_id: runId } },
    }),
  );
  const base = `/workspaces/${kb.workspace_id}/knowledge-bases/${kb.id}/evaluations`;
  if (run.status === "succeeded" && run.report_id) {
    redirect(`${base}/reports/${run.report_id}`);
  }
  const pending = runPending(run.status);
  return (
    <div className="grid gap-6">
      <AutoRefresh active={pending} seconds={2} />
      <nav className="text-sm text-zinc-600">
        <Link href={base} className="hover:underline">Evaluations</Link> /{" "}
        <Link href={`${base}/datasets/${run.dataset_id}?version=${run.dataset_version}`} className="hover:underline">
          Dataset version {run.dataset_version}
        </Link>{" "}
        / <span className="font-medium text-zinc-900">Run</span>
      </nav>
      <Card title="Evaluation run">
        <dl className="grid grid-cols-[auto_1fr] gap-x-6 gap-y-2 text-sm">
          <dt className="text-zinc-500">Status</dt>
          <dd><Badge>{run.status}</Badge></dd>
          <dt className="text-zinc-500">Queued</dt>
          <dd>{formatDate(run.created_at)}</dd>
          {run.started_at && (
            <>
              <dt className="text-zinc-500">Started</dt>
              <dd>{formatDate(run.started_at)}</dd>
            </>
          )}
          <dt className="text-zinc-500">Attempts</dt>
          <dd>{run.attempts}</dd>
          <dt className="text-zinc-500">Configurations</dt>
          <dd>{run.configurations.map((config) => config.name).join(", ")}</dd>
        </dl>
        {pending ? (
          <p className="mt-4 text-sm text-zinc-600">
            The evaluation worker runs it in the background. This page opens the report when it is ready.
          </p>
        ) : (
          <p role="alert" className="mt-4 text-sm text-red-700">
            {runErrorMessage(run.error_code)}
          </p>
        )}
      </Card>
    </div>
  );
}
